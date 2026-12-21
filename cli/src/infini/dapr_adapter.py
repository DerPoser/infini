"""Local Loopfile execution with a Dapr Agents tool registry."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from graphlib import CycleError, TopologicalSorter
from importlib.metadata import version
from pathlib import Path
from threading import Lock
from time import monotonic

import yaml

from .mock import mock_execute, mock_verify
from .parse import Loopfile, Step, parse, to_dict
from .trace import (
    CheckResult,
    StepTrace,
    Trace,
    add_step,
    add_verification,
    finalize_trace,
    load_trace,
    new_trace,
    save_trace,
)


def _sdk():
    try:
        from dapr_agents.tool import AgentTool
        from dapr_agents.tool.executor import AgentToolExecutor
    except ImportError as exc:
        raise RuntimeError(
            "Dapr Agents is unavailable. Install with pip install 'infini-cli[dapr-agents]'."
        ) from exc
    return AgentTool, AgentToolExecutor


def _ordered(loop: Loopfile) -> list[Step]:
    steps = {s.id: s for s in loop.steps}
    agents = {a.name for a in loop.agents}
    if len(steps) != len(loop.steps) or len(agents) != len(loop.agents):
        raise ValueError("Duplicate step ID or agent name")
    for step in loop.steps:
        if step.uses not in agents:
            raise ValueError(f"{step.id}: unknown agent {step.uses}")
        for parent in step.depends_on:
            if parent not in steps:
                raise ValueError(f"{step.id}: unknown dependency {parent}")
        if len(set(step.produces)) != len(step.produces):
            raise ValueError(f"{step.id}: duplicate artifact")
    try:
        graph = TopologicalSorter({s.id: s.depends_on for s in loop.steps})
        return [steps[key] for key in graph.static_order()]
    except CycleError as exc:
        raise ValueError(f"Dependency cycle: {exc.args[1]}") from exc


def _receipt(step: Step):
    """Build an isolated offline tool. Its output depends on its actual inputs."""

    def simulate(inputs: dict) -> dict:
        """Return JSON receipts for this step's declared artifacts."""
        payload = json.dumps([step.id, step.uses, step.action, inputs], sort_keys=True)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        return {key: json.dumps({"artifact": key, "input_sha256": digest}) for key in step.produces}

    return simulate


def _limits(loop, max_iterations, *, strict=False):
    caps = {
        "iterations": max_iterations,
        "tokens": loop.budget.tokens,
        "dollars": loop.budget.dollars,
        "minutes": loop.budget.minutes,
    }
    for predicate in loop.stop_when:
        match = re.fullmatch(
            r"(cost|dollars|minutes|tokens|iterations)>=(\d+(?:\.\d+)?)", predicate
        )
        if strict and not match and predicate != "all_verify_passed":
            raise ValueError(f"Unsupported local stop condition: {predicate}")
        if match:
            name, number = match.groups()
            key = "dollars" if name == "cost" else name
            limit = float(number) if key in ("minutes", "dollars") else int(float(number))
            caps[key] = limit if caps[key] is None else min(limit, caps[key])
    if caps["iterations"] < 1:
        raise ValueError("At least one iteration is required")
    return caps


def _exhausted(trace, caps, start, mock):
    for unit in ("tokens", "dollars", "minutes"):
        spent = trace.budget[f"spent_{unit}"]
        if unit == "minutes" and not mock:
            spent = (monotonic() - start) / 60
            trace.budget["spent_minutes"] = round(spent, 6)
        if caps[unit] is not None and spent >= caps[unit]:
            trace.extensions["loop_brakes"]["tripped"] = unit
            return True
    return False


def _check(check, outputs, mock):
    name, _, predicate = check.rpartition(":")
    matches = [artifacts[name] for artifacts in outputs.values() if name in artifacts]
    if not matches:
        return False
    if predicate == "exists":
        return True
    if predicate == "non_empty":
        return all(value.strip() for value in matches)
    if predicate == "valid_json":
        try:
            for value in matches:
                json.loads(value)
            return True
        except ValueError:
            return False
    return mock and predicate == "every_claim_has_citation"


class DaprAgentsAdapter:
    """Bind actions to trusted local AgentTools. YAML never imports a tool."""

    name = "dapr-agents"
    type = "execution"
    spec = "LOOPFILE-1.0"
    min_engine_version = "1.3.0"
    parse = staticmethod(parse)

    def __init__(self, executor=None):
        self.executor = executor
        self._running = Lock()
        self.outputs: dict[str, dict[str, str]] = {}

    def preflight(self, loop: Loopfile) -> dict[str, str]:
        """Resolve the entire graph against the caller's registry without invoking it."""
        _, Executor = _sdk()
        if not isinstance(self.executor, Executor):
            raise TypeError("Supply a local Dapr AgentToolExecutor before preflight")
        ordered = _ordered(loop)
        _limits(loop, 5, strict=True)
        if (
            loop.verify.semantic
            or loop.tools
            or any("command" in step for step in loop.raw.get("STEPS", []))
        ):
            raise ValueError("Local tools cannot run semantic checks, MCP or shell commands")
        produced = {s.id: s.produces for s in loop.steps}
        artifacts = {name for names in produced.values() for name in names}
        for check in loop.verify.syntactic:
            name, _, predicate = check.rpartition(":")
            if check != "steps:all_executed" and (
                name not in artifacts or predicate not in {"exists", "valid_json", "non_empty"}
            ):
                raise ValueError(f"Unsupported local verification: {check}")
        bindings = {}
        errors = []
        for step in ordered:
            tool = self.executor.get_tool(step.action)
            # Dapr folds case, spaces and underscores. Never accidentally
            # select another deployment's similarly named action.
            if tool is None or tool.name != step.action:
                errors.append(f"{step.id}: no exact binding for {step.action!r}")
            elif (
                tool.source != "local"
                or set(tool.args_schema) != {"inputs"}
                or (tool.args_schema["inputs"].get("type") != "object")
            ):
                errors.append(
                    f"{step.id}: {step.action!r} must be a local tool taking inputs: dict"
                )
            else:
                # Check the nested input shape before any producer runs.
                probe = {
                    parent: dict.fromkeys(produced[parent], "{}") for parent in step.depends_on
                }
                try:
                    tool.args_model.model_validate({"inputs": probe})
                except ValueError:
                    errors.append(f"{step.id}: incompatible inputs for {step.action!r}")
                else:
                    bindings[step.id] = tool.name
        if errors:
            raise ValueError("; ".join(errors))
        return bindings

    def run(self, loopfile: Loopfile, **kwargs) -> Trace:
        """Synchronous entry point. In an event loop use await adapter.arun(...)."""
        return asyncio.run(self.arun(loopfile, **kwargs))

    async def arun(self, loopfile: Loopfile, **kwargs) -> Trace:
        """Use a separate instance for each concurrent run."""
        if not self._running.acquire(blocking=False):
            raise RuntimeError("Dapr Agents adapter already running")
        try:
            return await self._execute(loopfile, **kwargs)
        finally:
            self._running.release()

    async def _execute(
        self,
        loopfile: Loopfile,
        *,
        mock: bool = True,
        output_dir: str | Path = "runs/latest",
        max_iterations: int = 5,
        verbose: bool = True,
    ) -> Trace:
        """Run registered tools or isolated offline tools, never a mix of the two."""
        self.outputs = {}
        Tool, Executor = _sdk()
        steps = _ordered(loopfile)
        caps = _limits(loopfile, max_iterations)
        if mock:
            # Arbitrary action strings need not be valid or unique Dapr names.
            bindings = {s.id: f"step{i}" for i, s in enumerate(steps)}
            executor = Executor(tools=[Tool(name=bindings[s.id], func=_receipt(s)) for s in steps])
        else:
            bindings = self.preflight(loopfile)
            executor = self.executor

        path = Path(output_dir) / "run.json"
        trace = new_trace(
            loopfile.name, yaml.safe_dump(to_dict(loopfile), sort_keys=False), self.name
        )
        trace.engine.update(version=version("dapr-agents"), adapter="adapters/dapr-agents")
        trace.provenance = {"artifact_hashes": {}}
        trace.extensions["loop_brakes"] = caps.copy()
        trace.extensions[self.name] = {"mock": mock, "bindings": bindings}
        if loopfile.tools:
            from .mcp_runtime import plan_mcp_runtime

            trace.extensions["mcp"] = plan_mcp_runtime(loopfile.tools)

        start = monotonic()
        outcome = "unverified"
        agents = {a.name: a for a in loopfile.agents}
        try:
            for iteration in range(1, caps["iterations"] + 1):
                trace.iterations = iteration
                self.outputs = {}
                for step in steps:
                    await self._dispatch(
                        step,
                        agents[step.uses],
                        bindings[step.id],
                        executor,
                        trace,
                        caps,
                        start,
                        mock,
                        path,
                    )
                    if "tripped" in trace.extensions["loop_brakes"]:
                        outcome = "budget_exceeded"
                        break
                if outcome == "budget_exceeded":
                    break
                if self.verify(loopfile, trace):
                    outcome = "verified"
                    break
        except Exception as exc:
            finalize_trace(trace, "error")
            save_trace(trace, path)
            raise RuntimeError(f"Dapr Agents execution failed: {exc}") from exc
        finalize_trace(trace, outcome)
        save_trace(trace, path)
        if verbose:
            print(f"Dapr Agents {trace.engine['version']}: {len(trace.steps)} calls, {outcome}")
        return trace

    async def _dispatch(self, step, agent, binding, executor, trace, caps, start, mock, path):
        retries = (step.retry or {}).get("max", 0)
        for attempt in range(retries + 1):
            if attempt and not mock:
                mode = step.retry.get("backoff", "constant")
                delay = {"constant": 1, "linear": attempt, "exponential": 2 ** (attempt - 1)}[mode]
                remaining = caps["minutes"] * 60 - (monotonic() - start)
                await asyncio.sleep(max(0, min(delay, remaining)))
            if _exhausted(trace, caps, start, mock):
                return
            inputs = {key: self.outputs[key].copy() for key in step.depends_on}
            before = monotonic()
            result = await executor.run_tool(binding, inputs=inputs)
            elapsed = (monotonic() - before) / 60
            # The SDK can return a ToolResult with isError=True instead of raising.
            ok = (
                isinstance(result, dict)
                and set(result) == set(step.produces)
                and all(isinstance(v, str) for v in result.values())
            )
            cost = (
                mock_execute(
                    step.id,
                    step.name,
                    step.action,
                    agent.role,
                    agent.model_tier,
                    step.produces,
                    trace.loopfile,
                    trace.iterations,
                    attempt,
                )
                if mock
                else None
            )
            add_step(
                trace,
                step.id,
                step.name,
                agent.name,
                step.action,
                list(step.produces) if ok else [],
                cost.cost_dollars if cost else 0,
                cost.cost_minutes if cost else elapsed,
                cost.tokens_in if cost else 0,
                cost.tokens_out if cost else 0,
                status="ok" if ok else "failed",
                retry_attempt=attempt or None,
            )
            trace.steps[-1].extensions[self.name] = {
                "tool": binding,
                "parents": step.depends_on,
                "iteration": trace.iterations,
            }
            exhausted = _exhausted(trace, caps, start, mock)
            save_trace(trace, path)
            if ok:
                self.outputs[step.id] = result.copy()
                return
            if exhausted or attempt == retries:
                raise RuntimeError(f"{step.id}: {step.action} failed or returned invalid artifacts")

    def verify(self, loopfile: Loopfile, trace: Trace) -> bool:
        """Verify only this iteration's returned artifacts, never stale files."""
        mock = trace.extensions[self.name]["mock"]
        start = len(trace.verifications)
        for check in loopfile.verify.syntactic:
            if check == "steps:all_executed":
                passed = set(self.outputs) == {s.id for s in loopfile.steps}
            else:
                passed = _check(check, self.outputs, mock)
            detail = "simulated artifacts" if mock else "local tool output"
            add_verification(trace, check, passed, detail=detail)
        scores = []
        threshold = loopfile.verify.confidence_threshold
        for check in loopfile.verify.semantic:
            passed, score = mock_verify(
                check if check.startswith(("judge:", "rubric:")) else "judge:" + check,
                loopfile.name,
                trace.iterations,
                threshold,
                deterministic=True,
            )
            minimum = re.search(r">=(\d+(?:\.\d+)?)$", check)
            if minimum:
                passed = passed and score >= float(minimum[1])
            add_verification(trace, check, passed, score, detail="simulated model score")
            scores.append(score)
        return all(c.status == "pass" for c in trace.verifications[start:]) and (
            not scores or sum(scores) / len(scores) >= threshold
        )

    def inspect(self, run_dir: str | Path) -> Trace:
        """Read a Dapr trace, verifying its signature when present."""
        data = load_trace(Path(run_dir) / "run.json")
        if data["engine"]["type"] != self.name:
            raise ValueError("Not a Dapr Agents trace")
        if "engine_signature" in data["provenance"]:
            from .crypto import verify_trace_dict

            valid, reason = verify_trace_dict(data)
            if not valid:
                raise ValueError(reason)
        data["steps"] = [StepTrace(**s) for s in data["steps"]]
        data["verifications"] = [CheckResult(**v) for v in data["verifications"]]
        return Trace(**data)


ADAPTER = DaprAgentsAdapter
