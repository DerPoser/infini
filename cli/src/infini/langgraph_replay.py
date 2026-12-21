"""Portable checkpoints for the offline LangGraph adapter.

The mock engine's state consists of artifact names and budget use. Store the
initial state once, then fold the recorded step deltas up to the resume point.
Never persist provider configuration, tool environments or the raw Loopfile.
"""
from __future__ import annotations

from dataclasses import dataclass
from graphlib import TopologicalSorter
from math import isfinite

from .parse import Loopfile, Verify
from .trace import StepTrace, Trace, add_verification


def zero_cost() -> dict:
    return {"spent_dollars": 0.0, "spent_minutes": 0.0, "spent_tokens": 0}


def charge(spent: dict, cost: dict) -> None:
    dollars, minutes, tokens = cost["dollars"], cost["minutes"], cost["tokens"]["total"]
    if not all(isfinite(n) and n >= 0 for n in (dollars, minutes, tokens)):
        raise ValueError("Invalid LangGraph step cost")
    spent["spent_dollars"] = round(spent["spent_dollars"] + dollars, 4)
    spent["spent_minutes"] = round(spent["spent_minutes"] + minutes, 2)
    spent["spent_tokens"] += tokens


@dataclass
class MockCheckpoint:
    name: str
    nodes: list[dict]
    verify: Verify
    limits: dict
    outputs: dict[str, list[str]]
    spent: dict
    mode: str = "mock"
    version: int = 1

    @classmethod
    def start(cls, loopfile: Loopfile, graph: dict) -> MockCheckpoint:
        nodes = graph["nodes"]
        if len(nodes) != len(loopfile.steps):
            raise ValueError("LangGraph replay requires unique step IDs")
        deps = {key: [] for key in nodes}
        for edge in graph["edges"]:
            if not edge.get("conditional"):
                deps[edge["to"]].append(edge["from"])
        unknown = {dep for group in deps.values() for dep in group} - nodes.keys()
        if unknown:
            raise ValueError(f"Unknown LangGraph dependencies: {sorted(unknown)}")
        # Keep the declared order whenever it is already topological.
        order = list(nodes)
        ranks = {key: i for i, key in enumerate(order)}
        if any(ranks[dep] >= ranks[key] for key in deps for dep in deps[key]):
            order = list(TopologicalSorter(deps).static_order())
        plan = [dict(nodes[key], depends_on=deps[key]) for key in order]
        budget = loopfile.budget
        limits = {"dollars": budget.dollars, "minutes": budget.minutes, "tokens": budget.tokens}
        return cls(loopfile.name, plan, loopfile.verify, limits, {}, zero_cost())

    @classmethod
    def restore(cls, original: dict, step_id: str | None) -> tuple[MockCheckpoint, list[StepTrace]]:
        data = (original.get("extensions") or {}).get("langgraph")
        if not isinstance(data, dict) or data.get("mode") != "mock" or data.get("version") != 1:
            raise ValueError("Missing or unsupported LangGraph checkpoint. Run again with --engine langgraph --mock.")
        state = cls(**{**data, "verify": Verify(**data["verify"])})
        if not isinstance(state.outputs, dict) or set(state.spent) != set(zero_cost()):
            raise ValueError("Incomplete LangGraph outputs or budget")
        if not all(isfinite(n) and n >= 0 for n in state.spent.values()):
            raise ValueError("Invalid LangGraph prefix cost")
        if original["iterations"] != 1:
            raise ValueError("Expected one LangGraph mock iteration")
        steps = [StepTrace(**s) for s in original["steps"]]
        ids = [step.id for step in steps]
        if not ids:
            raise ValueError("LangGraph trace has no recorded steps")
        planned = [node["id"] for node in state.nodes]
        if ids != planned[:len(ids)] or len(set(planned)) != len(planned):
            raise ValueError("LangGraph checkpoint does not match the recorded steps")
        if step_id is None:
            step_id = ids[0]
        if step_id not in ids:
            raise ValueError(f"Step {step_id} not found in LangGraph trace")
        index = ids.index(step_id)
        for node, step in zip(state.nodes[:index], steps[:index], strict=True):
            if step.extensions.get("inputs") != state.inputs(node):
                raise ValueError(f"Missing or inconsistent inputs before {step.id}")
            state.record(step)
        if steps[index].extensions.get("inputs") != state.inputs(state.nodes[index]):
            raise ValueError(f"Missing or inconsistent inputs for {step_id}")
        state.nodes = state.nodes[index:]
        return state, steps[index:]

    def mutate(self, changes: dict) -> None:
        """Override only the selected invocation, including its resolved tier."""
        for key, value in changes.items():
            if key == "produces":
                if not isinstance(value, list) or not all(isinstance(s, str) for s in value):
                    raise ValueError("produces must be a list of artifact names")
            elif key not in {"action", "model_tier"} or not isinstance(value, str) or not value:
                raise ValueError(f"Unsupported LangGraph mutation or value: {key}")
        self.nodes[0].update(changes)

    def inputs(self, node: dict) -> dict:
        missing = [key for key in node["depends_on"] if key not in self.outputs]
        if missing:
            raise ValueError(f"Missing LangGraph outputs for {missing}")
        return {key: self.outputs[key] for key in node["depends_on"]}

    def record(self, step: StepTrace) -> None:
        if step.status != "ok":
            raise ValueError(f"Cannot restore unsuccessful mock step {step.id}")
        self.outputs[step.id] = step.artifacts
        charge(self.spent, step.cost)

    def exhausted(self) -> bool:
        return any(
            self.limits[key] is not None and self.spent[f"spent_{key}"] >= self.limits[key]
            for key in ("dollars", "minutes", "tokens")
        )

    def verify_trace(self, trace: Trace) -> str:
        # In a mock run only artifact names exist. Do not inspect the host or
        # run commands from a trace. Other checks keep the adapter's simulation.
        artifacts = {name for output in self.outputs.values() for name in output}
        for check in self.verify.syntactic:
            passed = not check.endswith(":exists") or check.removesuffix(":exists") in artifacts
            add_verification(trace, check, passed)
        threshold = self.verify.confidence_threshold
        for check in self.verify.semantic:
            confidence = min(100, threshold + 5)
            add_verification(trace, check, confidence >= threshold, float(confidence))
        return "verified" if all(v.status == "pass" for v in trace.verifications) else "unverified"
