"""Replay must restore simulated Dapr receipts, never redispatch local tools."""

import json
from pathlib import Path

import pytest
from infini.dapr_adapter import DaprAgentsAdapter
from infini.parse import parse_file

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "adapters/dapr-agents/examples/Loopfile.yaml"


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    pytest.importorskip("dapr_agents")
    monkeypatch.chdir(tmp_path)
    return DaprAgentsAdapter()


def test_restore_prefix_and_propagate_mutations(adapter, monkeypatch):
    from dapr_agents.tool.executor import AgentToolExecutor

    original = adapter.run(parse_file(EXAMPLE), output_dir="source")
    path = Path("source/run.json")
    before = path.read_bytes()
    outputs = adapter.outputs
    calls = []
    dispatch = AgentToolExecutor.run_tool

    async def counted(self, name, **kwargs):
        calls.append((name, kwargs["inputs"]))
        return await dispatch(self, name, **kwargs)

    monkeypatch.setattr(AgentToolExecutor, "run_tool", counted)
    replay = adapter.replay(
        "source", "deliveries", {"action": "recount", "name": "Recount"}, output_dir="new"
    )
    assert [name for name, _ in calls] == ["step1", "step2"]
    assert calls[-1][1]["orders"] == outputs["orders"]
    assert calls[-1][1]["deliveries"] != outputs["deliveries"]
    assert adapter.outputs["reconcile"] != outputs["reconcile"]
    assert replay.steps[0].name == "Recount" and replay.steps[0].action == "recount"
    assert replay.replay_of == str(path) and replay.replay_from_step == "deliveries"
    assert replay.loopfile_hash != original.loopfile_hash
    assert replay.budget == original.budget
    assert replay.outcome == "verified" and len(replay.verifications) == 3
    assert adapter.inspect("new") == replay
    assert path.read_bytes() == before

    # A replay can itself supply a checkpoint, including the restored prefix.
    after = adapter.outputs
    second = adapter.replay("new", "reconcile", output_dir="again")
    assert len(calls) == 3 and adapter.outputs == after
    assert second.loopfile_hash == replay.loopfile_hash


def test_replay_enforces_cumulative_budget_and_rechecks(adapter):
    loop = parse_file(EXAMPLE)
    full = adapter.run(loop, output_dir="full")
    loop.budget.tokens = full.budget["spent_tokens"] - 1
    original = adapter.run(loop, output_dir="capped")
    replay = adapter.replay("capped", "reconcile", output_dir="new")
    assert replay.outcome == original.outcome == "budget_exceeded"
    assert replay.budget == original.budget and not replay.verifications

    loop.budget.tokens = None
    loop.verify.syntactic = ["missing:exists"]
    loop.stop_when = ["iterations>=2"]
    adapter.run(loop, output_dir="failed")
    replay = adapter.replay("failed", "reconcile", output_dir="retry")
    assert replay.outcome == "unverified"
    assert [s.id for s in replay.steps] == ["reconcile", "orders", "deliveries", "reconcile"]
    assert [v.status for v in replay.verifications] == ["fail", "fail"]


def test_replay_freezes_lesson_context_without_writing_memory(adapter):
    loop = parse_file(EXAMPLE)
    loop.raw["memory"] = {"persist": True, "context_window": 1}
    adapter.run(loop, output_dir="source")
    first = adapter.outputs
    source = adapter.run(loop, output_dir="source")
    assert adapter.outputs != first
    second = adapter.outputs
    replay = adapter.replay("source", None, output_dir="other")
    assert adapter.outputs == second
    assert replay.loopfile_hash == source.loopfile_hash
    assert not replay.lessons and not Path("other/.infini-memory").exists()


def test_bad_request_never_overwrites_or_creates_a_run(adapter):
    adapter.run(parse_file(EXAMPLE), output_dir="source")
    path = Path("source/run.json")
    before = path.read_bytes()
    for target in ("source", "source/another", "."):
        with pytest.raises(ValueError, match="directory"):
            adapter.replay("source", output_dir=target)
    for step, changes in (("bad", {}), ("orders", {"id": "new"}), ("orders", {"name": 1})):
        with pytest.raises(ValueError):
            adapter.replay("source", step, changes, output_dir="new")
    assert path.read_bytes() == before

    trace = json.loads(before)
    del trace["extensions"]["dapr-agents"]["checkpoints"]["orders"]
    path.write_text(json.dumps(trace))
    with pytest.raises(ValueError, match="checkpoint"):
        adapter.replay("source", "deliveries", output_dir="new")
    assert not Path("new").exists()


def test_local_calls_have_no_replay_data(adapter):
    from dapr_agents.tool import AgentTool
    from dapr_agents.tool.executor import AgentToolExecutor

    def reader(inputs: dict) -> dict:
        """Local data."""
        return {"orders.json": "private text"}

    adapter.executor = AgentToolExecutor(tools=[AgentTool(name="read_orders", func=reader)])
    loop = parse_file(EXAMPLE)
    loop.steps = loop.steps[:1]
    loop.verify.syntactic = ["orders.json:exists"]
    trace = adapter.run(loop, mock=False, output_dir="source")
    assert "private text" not in trace.to_json()
    assert "plan" not in trace.extensions["dapr-agents"]
    with pytest.raises(ValueError, match="local tools"):
        adapter.replay("source", "orders", output_dir="new")
    assert not Path("new").exists()
