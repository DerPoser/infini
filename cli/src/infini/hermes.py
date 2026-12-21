"""Opt-in, text-only Hermes execution for local OpenAI-compatible servers."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .engine import run as run_reference
from .parse import Loopfile
from .trace import (
    Trace,
    _now_iso,
    add_step,
    add_verification,
    finalize_trace,
    new_trace,
    save_trace,
)
from .verifier import SyntacticVerifier


def _plan(loop: Loopfile):
    """Validate the entire plan before sending the first prompt."""
    agents = {a["name"]: a for a in loop.raw["AGENTS"]}
    steps = {s.id: s for s in loop.steps}
    if len(steps) != len(loop.steps) or len(agents) != len(loop.agents):
        raise ValueError("Duplicate step or agent name")
    if (
        loop.tools
        or any(a.tools for a in loop.agents)
        or any("command" in s for s in loop.raw["STEPS"])
    ):
        raise ValueError("Hermes text runs do not support tools or shell commands")
    if (
        set(loop.engine or {}) - {"type", "adapter"}
        or loop.budget.payment_method != "api_key"
    ):
        raise ValueError("Hermes does not implement governance or payment extensions")
    if loop.state or loop.lessons or loop.raw.get("memory"):
        raise ValueError(
            "Hermes text runs use independent sessions without persistent state"
        )
    if loop.verify.semantic:
        raise ValueError(
            "Live Hermes requires deterministic checks, not semantic judges"
        )
    files = set()
    for step in loop.steps:
        if step.uses not in agents or not steps.keys() >= set(step.depends_on):
            raise ValueError("Unknown agent or step dependency")
        if step.retry or len(step.produces) > 1:
            raise ValueError("Use one text output per step and omit automatic retries")
        for name in step.produces:
            path = Path(name)
            if (
                not path.parts
                or path.anchor
                or ".." in path.parts
                or "\\" in name
                or ":" in name
                or path.as_posix() != name
                or "\x00" in name
                or name in files
                or any(parent.as_posix() in files for parent in path.parents)
                or any(Path(previous).is_relative_to(path) for previous in files)
            ):
                raise ValueError("Expected distinct relative artifact paths")
            files.add(name)
    for check in loop.verify.syntactic:
        if check in {"schema:valid", "steps:all_executed"}:
            continue
        name, _, op = check.partition(":")
        if name not in files or not (
            op in {"exists", "non_empty", "valid_json"} or op.startswith("contains:")
        ):
            raise ValueError("Use a supported file check on a declared text output")
    order = TopologicalSorter({s.id: s.depends_on for s in loop.steps}).static_order()
    try:
        return agents, [steps[s] for s in order]
    except CycleError as exc:
        raise ValueError("Cyclic step dependencies") from exc


def _runtime():
    url = os.environ.get("INFINI_HERMES_BASE_URL", "")
    model = os.environ.get("INFINI_HERMES_MODEL", "").strip()
    parts = urlsplit(url)
    if (
        not model
        or parts.scheme != "http"
        or parts.hostname not in {"127.0.0.1", "::1"}
        or parts.username is not None
        or not parts.port
        or parts.query
        or parts.fragment
    ):
        raise ValueError(
            "Set INFINI_HERMES_MODEL and INFINI_HERMES_BASE_URL "
            "for a local unmetered server, e.g. http://127.0.0.1:8080/v1"
        )
    return {"INFINI_HERMES_MODEL": model, "INFINI_HERMES_BASE_URL": url}


def _turn(prompt: dict, config: dict, timeout: float):
    # No inherited provider credentials, shell, working tree or shared session.
    with tempfile.TemporaryDirectory() as home:
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}
        env.update(
            config, HOME=home, USERPROFILE=home, HERMES_HOME=str(Path(home) / ".hermes")
        )
        proc = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).with_name("_hermes_worker.py"))],
            input=json.dumps(prompt, ensure_ascii=False),
            encoding="utf-8",
            cwd=home,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    if proc.returncode:
        raise RuntimeError(
            "Hermes failed. Check the hermes extra, local model and endpoint"
        )
    try:
        result = json.loads(proc.stdout)
        text = result["output"]
        tokens = [result["tokens_in"], result["tokens_out"]]
        cost = result["dollars"]
        if (
            not isinstance(text, str)
            or not text.strip()
            or any(type(n) is not int or n < 0 for n in tokens)
            or type(cost) not in (int, float)
            or not math.isfinite(cost)
            or cost < 0
        ):
            raise ValueError
        text.encode("utf-8")
        return result
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        raise RuntimeError("Invalid Hermes response or missing usage") from exc


def _limits(loop, max_iterations):
    caps = {
        "iterations": max_iterations,
        "tokens": loop.budget.tokens or math.inf,
        "dollars": loop.budget.dollars,
    }
    for pred in loop.stop_when:
        if pred == "all_verify_passed":
            continue
        match = re.fullmatch(r"(iterations|tokens|dollars|cost)>=(\d+(?:\.\d+)?)", pred)
        if not match:
            raise ValueError("Unsupported Hermes stop condition")
        key, value = match.groups()
        key = "dollars" if key == "cost" else key
        caps[key] = min(caps[key], float(value) if key == "dollars" else int(value))
    if not math.isfinite(loop.budget.minutes * 60) or not math.isfinite(
        loop.budget.dollars
    ):
        raise ValueError("Hermes requires finite budgets")
    if caps["iterations"] < 1:
        raise ValueError("Expected at least one iteration")
    return caps


def run(
    loop: Loopfile,
    output_dir="runs/latest",
    mock=True,
    max_iterations=5,
    verbose=True,
    deterministic=False,
) -> Trace:
    root = Path(output_dir).resolve()
    target = root / "run.json"
    if mock:
        trace = run_reference(
            loop,
            root,
            mock=True,
            max_iterations=max_iterations,
            verbose=False,
            deterministic=deterministic,
        )
        trace.engine["type"] = "hermes"
        trace.extensions["hermes"] = {"mode": "mock", "executor": "infini-reference"}
        save_trace(trace, target)
        return trace

    # The generic serializer drops agent prompts, which affect live output.
    source = yaml.safe_dump(loop.raw, sort_keys=False)
    trace = new_trace(loop.name, source, engine_type="hermes")
    meta = trace.extensions["hermes"] = {"mode": "live", "billing": "unmetered local"}
    started = time.monotonic()
    spent = 0.0

    def finish(outcome, reason=None):
        if reason:
            meta["error"] = reason
        finalize_trace(trace, outcome)
        save_trace(trace, target)
        return trace

    try:
        agents, steps = _plan(loop)
        caps = _limits(loop, max_iterations)
        deadline = started + 60 * loop.budget.minutes
        config = _runtime()
        meta["model"] = config["INFINI_HERMES_MODEL"]
    except ValueError as exc:
        return finish("error", str(exc))
    except OverflowError:
        return finish("error", "Hermes budget out of range")

    root.mkdir(parents=True, exist_ok=True)
    for iteration in range(1, caps["iterations"] + 1):
        trace.iterations = iteration
        outputs = {}
        # A previous run's files must never satisfy this iteration's checks.
        folder = Path(tempfile.mkdtemp(prefix="hermes-", dir=root))
        for step in steps:
            if (
                time.monotonic() >= deadline
                or caps["tokens"] <= 0
                or caps["dollars"] <= 0
            ):
                return finish("budget_exceeded", "No remaining budget")
            agent = agents[step.uses]
            prompt = {
                "objective": loop.objective,
                "iteration": iteration,
                "step": step.id,
                "name": step.name,
                "action": step.action,
                "agent": step.uses,
                "role": agent["role"],
                "instruction": agent.get("prompt", ""),
                "dependencies": {dep: outputs[dep] for dep in step.depends_on},
                "produces": step.produces,
                "response": "Return only the requested text. Do not write files.",
            }
            if verbose:
                print(f"Hermes: {step.id} (iteration {iteration})")
            began = time.monotonic()
            timestamp = _now_iso()
            try:
                reply = _turn(prompt, config, max(0.001, deadline - began))
            except (
                subprocess.TimeoutExpired,
                RuntimeError,
                OSError,
                UnicodeError,
                OverflowError,
            ) as exc:
                add_step(
                    trace,
                    step.id,
                    step.name,
                    step.uses,
                    step.action,
                    [],
                    cost_minutes=(time.monotonic() - began) / 60,
                    status="failed",
                )
                trace.steps[-1].started_at = timestamp
                if isinstance(exc, subprocess.TimeoutExpired):
                    return finish("budget_exceeded", "Hermes timed out")
                return finish(
                    "error",
                    str(exc)
                    if isinstance(exc, RuntimeError)
                    else "Could not start Hermes",
                )
            spent += reply["dollars"]
            add_step(
                trace,
                step.id,
                step.name,
                step.uses,
                step.action,
                [],
                cost_dollars=reply["dollars"],
                cost_minutes=(time.monotonic() - began) / 60,
                tokens_in=reply["tokens_in"],
                tokens_out=reply["tokens_out"],
            )
            entry = trace.steps[-1]
            entry.started_at = timestamp
            outputs[step.id] = reply["output"]
            entry.extensions["hermes"] = {
                "output": reply["output"],
                "cost_status": reply.get("cost_status", "unknown"),
            }
            trace.budget["spent_minutes"] = (time.monotonic() - started) / 60
            trace.budget["spent_dollars"] = spent
            for name in step.produces:
                path = folder / name
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("x", encoding="utf-8") as handle:
                        handle.write(reply["output"])
                except OSError:
                    entry.status = "failed"
                    return finish("error", "Could not save Hermes text artifact")
                entry.artifacts.append(path.relative_to(root).as_posix())
            save_trace(trace, target)
            if (
                time.monotonic() >= deadline
                or spent >= caps["dollars"]
                or trace.budget["spent_tokens"] >= caps["tokens"]
            ):
                return finish("budget_exceeded", "Hermes reached a budget limit")

        verified = True
        verifier = SyntacticVerifier(folder)
        for check in loop.verify.syntactic:
            if check == "steps:all_executed":
                passed = len(outputs) == len(steps)
                detail = f"{len(outputs)}/{len(steps)} steps completed"
            elif check == "schema:valid":
                passed, detail = True, "Validated by the Loopfile parser"
            else:
                passed, detail = verifier.check(check)
            add_verification(trace, check, passed, detail=detail)
            verified &= passed
        if verified:
            return finish("verified")
    return finish("unverified")
