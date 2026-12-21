"""Offline CrewAI execution. CrewAI runs the tasks with a local model."""

from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from graphlib import CycleError, TopologicalSorter
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from uuid import uuid4

import yaml

from .adapter_diff import diff
from .adapter_memory import AdapterMemory
from .adapter_verification import verify_artifacts
from .mock import mock_execute, mock_verify
from .parse import Loopfile, ParseError, Step, parse, to_dict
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


def _kickoff(runtime, loop, ordered, record, restored, context):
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
            goal=loop.objective + ("\n" + "\n".join(context) if context else ""),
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
    # A task used as context need not be scheduled again. The local model
    # returns only a JSON receipt, which can be reconstructed exactly.
    for previous in restored:
        task = tasks[previous.id]
        task.output = runtime.TaskOutput(
            name=task.name, description=task.description, agent=previous.agent,
            expected_output=task.expected_output,
            raw=json.dumps({"input_sha256": previous.extensions["crewai"]["input_sha256"]}),
        )
    crew = runtime.Crew(
        agents=list(agents.values()),
        tasks=list(tasks.values())[len(restored):],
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


def _snapshot(loop):
    """Keep only offline inputs. Do not copy tool configs or payment details."""
    raw = to_dict(loop)
    for key in ("ENGINE", "STATE", "LESSONS", "TOOLS", "description"):
        raw.pop(key)
    raw["BUDGET"] = {k: v for k, v in raw["BUDGET"].items()
                     if k in ("dollars", "minutes", "tokens") and v is not None}
    for step in raw["STEPS"]:
        if step["retry"] is None:
            del step["retry"]
    return raw


class CrewAIAdapter:
    """Map Loopfile agents and dependencies to a native sequential Crew."""

    name = "crewai"
    spec = "LOOPFILE-1.0"
    type = "execution"
    min_engine_version = "1.15.54"
    parse = staticmethod(parse)
    diff = staticmethod(diff)
    verify_artifacts = staticmethod(verify_artifacts)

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
        memory = AdapterMemory(loopfile, output_dir, self.name)
        return self._execute(loopfile, output_dir, max_iterations, verbose,
                             memory.recall(), memory=memory)

    def replay(self, run_dir, from_step=None, mutations=None, *, output_dir=None) -> Trace:
        """Resume at the first occurrence of a task with its original context."""
        source = self.inspect(run_dir)
        checkpoint = source.extensions.get(self.name, {})
        if checkpoint.get("mock") is not True or "loop" not in checkpoint:
            raise ValueError("Missing offline CrewAI checkpoint. Run the Loopfile again.")
        if mutations is None:
            mutations = {}
        if not isinstance(mutations, dict) or set(mutations) - {"name", "action"} or any(
            not isinstance(v, str) or not v.strip() for v in mutations.values()
        ):
            raise ValueError("CrewAI accepts only name and action mutations")
        try:
            loop = parse(yaml.safe_dump(checkpoint["loop"]))
            ordered = _ordered_steps(loop)
            if from_step is None:
                from_step = ordered[0].id
            index = [step.id for step in ordered].index(from_step)
            if len(source.steps) <= index or source.steps[index].id != from_step:
                raise ValueError(f"No recorded step {from_step}")
            prefix = source.steps[:index]
            for step, saved in zip(ordered, prefix):
                info = saved.extensions[self.name]
                costs = (saved.cost["tokens"]["total"], saved.cost["dollars"], saved.cost["minutes"])
                if any(not isfinite(cost) or cost < 0 for cost in costs):
                    raise ValueError("Invalid CrewAI checkpoint budget")
                if (saved.id != step.id or saved.status != "ok" or info["iteration"] != 1
                        or not re.fullmatch(r"[a-f0-9]{64}", info["input_sha256"])):
                    raise ValueError("Invalid CrewAI checkpoint prefix")
            for key, value in mutations.items():
                setattr(ordered[index], key, value)
            loop = parse(yaml.safe_dump(_snapshot(loop)))
            limit = source.extensions["loop_brakes"]["iterations"]
            context = checkpoint.get("context", [])
            if type(limit) is not int or limit < 1:
                raise ValueError("Invalid CrewAI checkpoint iteration limit")
            if not isinstance(context, list) or not all(isinstance(item, str) for item in context):
                raise ValueError("Invalid CrewAI checkpoint context")
        except (ParseError, TypeError, KeyError, ValueError, OverflowError) as exc:
            raise ValueError(f"Cannot restore CrewAI step {from_step}: {exc}") from exc
        dest = Path(output_dir) if output_dir is not None else Path("runs") / f"replay-{uuid4().hex}"
        if dest.resolve().is_relative_to(Path(run_dir).resolve()):
            raise ValueError("Replay destination must be outside the original run")
        dest.mkdir(parents=True, exist_ok=False)
        return self._execute(loop, dest, limit, False, context, restored=prefix,
                             original_hash=None if mutations else source.loopfile_hash,
                             replay_of=str(Path(run_dir) / "run.json"), from_step=from_step)

    def _execute(self, loopfile, output_dir, max_iterations, verbose, context, *,
                 memory=None, restored=(), replay_of=None, from_step=None, original_hash=None):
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
        trace.loopfile_hash = original_hash or trace.loopfile_hash
        trace.replay_of = replay_of
        trace.replay_from_step = from_step
        trace.extensions["crewai"] = {
            "mock": True, "process": "sequential", "loop": _snapshot(loopfile),
            "context": context, "restored": len(restored),
        }
        for previous in restored:
            trace.steps.append(previous)
            trace.budget["spent_tokens"] += previous.cost["tokens"]["total"]
            for unit, digits in (("dollars", 4), ("minutes", 2)):
                key = f"spent_{unit}"
                trace.budget[key] = round(trace.budget[key] + previous.cost[unit], digits)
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
                    prefix = restored if iteration == 1 else ()
                    completed = [s.id for s in prefix]
                    _kickoff(runtime, loopfile, ordered, record, prefix, context)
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
        if memory is not None:
            receipts = {s.id: {key: s.extensions["crewai"]["input_sha256"] for key in s.artifacts}
                        for s in trace.steps}
            memory.remember(trace, outputs=receipts)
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
