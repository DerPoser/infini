"""Offline CrewAI execution. CrewAI runs the tasks with a local model."""

from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock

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

_runtime_lock = RLock()


@contextmanager
def _offline_runtime():
    # CrewAI resets its "last kickoff" storage on every run. Do not erase a
    # user's normal history or mix results between simultaneous CLI processes.
    with _runtime_lock, TemporaryDirectory(prefix="infini-crew-") as storage:
        options = {
            "CREWAI_STORAGE_DIR": storage,
            "CREWAI_DISABLE_TELEMETRY": "true",
            "CREWAI_TRACING_ENABLED": "false",
            "PYTHON_DOTENV_DISABLED": "1",
        }
        original = {key: os.getenv(key) for key in options}
        os.environ.update(options)
        try:
            try:
                import crewai
            except ImportError as exc:
                raise RuntimeError(
                    "CrewAI could not load. Install the extra with pip install 'infini-cli[crewai]'."
                ) from exc
            yield crewai
        finally:
            for key, value in original.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def _ordered_steps(loop: Loopfile) -> list[Step]:
    agents = {a.name for a in loop.agents}
    steps = {s.id: s for s in loop.steps}
    if len(steps) != len(loop.steps) or len(agents) != len(loop.agents):
        raise RuntimeError("CrewAI requires unique step IDs and unique agent names")
    for step in loop.steps:
        if step.uses not in agents:
            raise RuntimeError(f"{step.id}: unknown agent {step.uses}")
        for parent in step.depends_on:
            if parent not in steps:
                raise RuntimeError(f"{step.id}: unknown dependency {parent}")
    graph = TopologicalSorter({s.id: s.depends_on for s in loop.steps})
    try:
        return [steps[key] for key in graph.static_order()]
    except CycleError as exc:
        raise RuntimeError(f"CrewAI dependency cycle: {exc.args[1]}") from exc


# CrewAI expects a module-level callback. Keep its state local to one kickoff.
_on_step = ContextVar("infini_crewai_on_step")


def _task_completed(output):
    _on_step.get()(output)


def _kickoff(runtime, loop, ordered, record):
    class LocalModel(runtime.BaseLLM):
        """Return a receipt for the actual prompt, including Task.context."""

        def get_input_tokens_count(self, messages, tools=None, response_model=None):
            return (len(str(messages)) + 3) // 4

        def call(self, messages, **kwargs):
            data = json.dumps(messages, sort_keys=True, ensure_ascii=False)
            digest = hashlib.sha256(data.encode()).hexdigest()
            return "Final Answer: " + json.dumps({"input_sha256": digest})

    agents = {
        a.name: runtime.Agent(
            role=a.name,
            goal=loop.objective,
            backstory=f"Loopfile role {a.role}",
            llm=LocalModel(model=f"offline/{a.model_tier}"),
            allow_delegation=False,
            max_retry_limit=0,
        )
        for a in loop.agents
    }
    tasks = {}
    for step in ordered:
        tasks[step.id] = runtime.Task(
            name=step.id,
            description=f"{step.id} {step.name}\n{step.action}",
            expected_output=json.dumps(step.produces),
            agent=agents[step.uses],
            # An omitted context would also include unrelated sibling tasks.
            context=[tasks[parent] for parent in step.depends_on],
        )
    crew = runtime.Crew(
        agents=list(agents.values()),
        tasks=list(tasks.values()),
        process=runtime.Process.sequential,
        task_callback=_task_completed,
        tracing=False,
        memory=False,
        cache=False,
        verbose=False,
    )
    token = _on_step.set(record)
    try:
        crew.kickoff()
    finally:
        _on_step.reset(token)


class _BudgetReached(Exception):
    """Stop sequential execution from the post-task callback."""


def _limits(loop, max_iterations):
    limits = {
        "dollars": loop.budget.dollars,
        "minutes": loop.budget.minutes,
        "tokens": loop.budget.tokens,
        "iterations": max_iterations,
    }
    for condition in loop.stop_when:
        match = re.fullmatch(
            r"(cost|dollars|minutes|tokens|iterations)>=(\d+(?:\.\d+)?)", condition
        )
        if match:
            name, number = match.groups()
            key = "dollars" if name == "cost" else name
            limit = (
                float(number) if key in ("dollars", "minutes") else int(float(number))
            )
            limits[key] = limit if limits[key] is None else min(limits[key], limit)
    return limits


def _exhausted(trace, limits):
    for unit in ("tokens", "dollars", "minutes"):
        if limits[unit] is not None and trace.budget[f"spent_{unit}"] >= limits[unit]:
            trace.extensions["loop_brakes"]["tripped"] = unit
            return True
    return False


class CrewAIAdapter:
    """Map Loopfile agents and dependencies to a native sequential Crew."""

    name = "crewai"
    spec = "LOOPFILE-1.0"
    type = "execution"
    min_engine_version = "1.15.54"
    parse = staticmethod(parse)

    def run(
        self,
        loopfile: Loopfile,
        mock: bool = True,
        output_dir: str | Path = "runs/latest",
        max_iterations: int = 5,
        verbose: bool = True,
    ) -> Trace:
        if not mock:
            raise RuntimeError(
                "CrewAI supports --mock only. Live providers are disabled."
            )
        ordered = _ordered_steps(loopfile)
        agents = {a.name: a for a in loopfile.agents}
        limits = _limits(loopfile, max_iterations)
        if limits["iterations"] < 1:
            raise RuntimeError("CrewAI requires at least one iteration")
        path = Path(output_dir) / "run.json"
        trace = new_trace(
            loopfile.name, yaml.safe_dump(to_dict(loopfile), sort_keys=False), self.name
        )
        trace.provenance = {"artifact_hashes": {}, "adapter": self.name}
        trace.extensions["loop_brakes"] = limits.copy()
        trace.extensions["crewai"] = {"mock": True, "process": "sequential"}
        if loopfile.tools:
            from .mcp_runtime import plan_mcp_runtime

            trace.extensions["mcp"] = plan_mcp_runtime(loopfile.tools)

        def record(output):
            if (
                len(completed) >= len(ordered)
                or output.name != ordered[len(completed)].id
            ):
                raise RuntimeError(f"Unexpected CrewAI task output: {output.name}")
            step = ordered[len(completed)]
            agent = agents[step.uses]
            receipt = json.loads(output.raw)
            # Only take cost estimates from INFINI's simulator. Completion
            # and dependency outputs come from the real CrewAI task callback.
            cost = mock_execute(
                step.id,
                step.name,
                step.action,
                agent.role,
                agent.model_tier,
                step.produces,
                loopfile.name,
                trace.iterations,
            )
            add_step(
                trace,
                step.id,
                step.name,
                agent.name,
                step.action,
                list(step.produces),
                cost.cost_dollars,
                cost.cost_minutes,
                cost.tokens_in,
                cost.tokens_out,
            )
            trace.steps[-1].extensions["crewai"] = {
                "input_sha256": receipt["input_sha256"],
                "depends_on": step.depends_on,
                "iteration": trace.iterations,
            }
            completed.append(step.id)
            save_trace(trace, path)
            if _exhausted(trace, limits):
                raise _BudgetReached

        outcome = "unverified"
        with _offline_runtime() as runtime:
            trace.engine.update(version=runtime.__version__, adapter="adapters/crewai")
            try:
                if _exhausted(trace, limits):
                    raise _BudgetReached
                for iteration in range(1, limits["iterations"] + 1):
                    trace.iterations = iteration
                    completed = []
                    _kickoff(runtime, loopfile, ordered, record)
                    if len(completed) != len(ordered):
                        raise RuntimeError("CrewAI did not complete all tasks")
                    if self.verify(loopfile, trace):
                        outcome = "verified"
                        break
            except _BudgetReached:
                outcome = "budget_exceeded"
            except Exception as exc:
                finalize_trace(trace, "error")
                save_trace(trace, path)
                raise RuntimeError(f"CrewAI execution failed: {exc}") from exc

        finalize_trace(trace, outcome)
        save_trace(trace, path)
        if verbose:
            print(
                f"CrewAI {trace.engine['version']} (offline): {len(trace.steps)} tasks, {outcome}"
            )
        return trace

    def verify(self, loopfile: Loopfile, trace: Trace) -> bool:
        """Check this iteration's receipts, never files from a previous run."""
        current = [
            s
            for s in trace.steps
            if s.extensions["crewai"]["iteration"] == trace.iterations
        ]
        artifacts = {name for s in current for name in s.artifacts}
        start = len(trace.verifications)
        for check in loopfile.verify.syntactic:
            name, _, predicate = check.partition(":")
            detail = "offline artifact declaration"
            if check == "steps:all_executed":
                passed = len(current) == len(loopfile.steps)
            elif predicate in {"exists", "non_empty", "valid_json", "every_claim_has_citation"}:
                passed = name in artifacts
                if predicate != "exists":
                    detail += f" (simulated {predicate})"
            else:
                passed, detail = False, "missing artifact or unsupported offline check"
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
            add_verification(
                trace, check, passed, score, detail="simulated model score"
            )
            scores.append(score)
        checks = trace.verifications[start:]
        return all(c.status == "pass" for c in checks) and (
            not scores or sum(scores) / len(scores) >= threshold
        )

    def inspect(self, run_dir: str | Path) -> Trace:
        """Read an offline trace, checking its signature when present."""
        data = load_trace(Path(run_dir) / "run.json")
        if data["engine"]["type"] != self.name:
            raise ValueError("Not a CrewAI trace")
        if "engine_signature" in data["provenance"]:
            from .crypto import verify_trace_dict

            valid, reason = verify_trace_dict(data)
            if not valid:
                raise ValueError(reason)
        data["steps"] = [StepTrace(**s) for s in data["steps"]]
        data["verifications"] = [CheckResult(**v) for v in data["verifications"]]
        return Trace(**data)


ADAPTER = CrewAIAdapter
