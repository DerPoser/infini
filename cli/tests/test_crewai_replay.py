"""A resumed crew must consume real saved context without running earlier tasks."""
import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from infini.adapter_memory import AdapterMemory
from infini.cli import cli
from infini.crewai_adapter import CrewAIAdapter
from infini.parse import parse_file

EXAMPLE = Path(__file__).resolve().parents[2] / "adapters/crewai/examples/release-review-loop.yaml"


@pytest.fixture
def native(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CREWAI_DISABLE_TELEMETRY", "true")
    monkeypatch.chdir(tmp_path)
    return pytest.importorskip("crewai")


def receipts(trace):
    return [s.extensions["crewai"]["input_sha256"] for s in trace.steps]


def test_resume_at_join_and_mutate_parent(native, monkeypatch):
    adapter = CrewAIAdapter()
    original = adapter.run(parse_file(EXAMPLE), output_dir="source")
    saved = Path("source/run.json").read_bytes()
    calls = []
    execute = native.Task.execute_sync

    def counted(self, *args, **kwargs):
        calls.append(self.name)
        return execute(self, *args, **kwargs)

    monkeypatch.setattr(native.Task, "execute_sync", counted)
    repeat = adapter.replay("source", "review", output_dir="same")
    assert calls == ["review"]
    assert receipts(repeat) == receipts(original)
    assert repeat.budget == original.budget
    assert repeat.loopfile_hash == original.loopfile_hash
    assert repeat.outcome == "verified"
    assert repeat.replay_of == str(Path("source/run.json"))
    assert repeat.replay_from_step == "review"
    assert repeat == adapter.inspect("same")
    calls.clear()
    changed = adapter.replay("source", "latency", {"action": "check_p99"}, output_dir="changed")
    assert calls == ["latency", "review"]
    assert receipts(changed)[0] == receipts(original)[0]
    assert all(a != b for a, b in zip(receipts(changed)[1:], receipts(original)[1:]))
    assert changed.steps[1].action == "check_p99"
    assert changed.verifications and changed.outcome == "verified"
    assert Path("source/run.json").read_bytes() == saved


def test_replay_rejects_bad_inputs_and_preserves_history(native):
    adapter = CrewAIAdapter()
    adapter.run(parse_file(EXAMPLE), output_dir="source")
    for step, changes in (("bad", {}), ("review", {"id": "bad"}), ("errors", {"action": 0})):
        with pytest.raises(ValueError):
            adapter.replay("source", step, changes, output_dir="bad")
        assert not Path("bad").exists()
    with pytest.raises(ValueError, match="outside"):
        adapter.replay("source", "review", output_dir="source")
    Path("existing").mkdir()
    with pytest.raises(FileExistsError):
        adapter.replay("source", "review", output_dir="existing")
    trace = json.loads(Path("source/run.json").read_text())
    trace["steps"][0]["status"] = "failed"
    Path("source/run.json").write_text(json.dumps(trace))
    with pytest.raises(ValueError, match="prefix"):
        adapter.replay("source", "review", output_dir="bad")


def test_memory_replay_uses_original_context(native):
    loop = parse_file(EXAMPLE)
    loop.raw["memory"] = {"persist": True, "artifacts": ["errors.md"]}
    adapter = CrewAIAdapter()
    first = adapter.run(loop, output_dir="run")
    second = adapter.run(loop, output_dir="run")
    assert receipts(first) != receipts(second)
    memory = AdapterMemory(loop, "run", "crewai")
    assert memory.artifacts() == {"errors": {"errors.md": receipts(second)[0]}}
    result = CliRunner().invoke(cli, ["replay", "run/run.json", "--step", "review", "-o", "redo"])
    assert result.exit_code == 0, (result.exception, result.output)
    assert receipts(adapter.inspect("redo")) == receipts(second)
    assert len(memory.recall()) == 2


def test_replay_preserves_spent_budget_and_rechecks(native):
    adapter = CrewAIAdapter()
    loop = parse_file(EXAMPLE)
    full = adapter.run(loop, output_dir="full")
    loop.budget.tokens = full.budget["spent_tokens"] - 1
    capped = adapter.run(loop, output_dir="capped")
    repeat = adapter.replay("capped", "review", output_dir="resume")
    assert repeat.outcome == capped.outcome == "budget_exceeded"
    assert repeat.budget == capped.budget
    assert not repeat.verifications
    loop.budget.tokens = None
    loop.verify.syntactic = ["missing:exists"]
    loop.stop_when = ["iterations>=2"]
    adapter.run(loop, output_dir="failed")
    replay = adapter.replay("failed", "review", output_dir="recheck")
    assert replay.iterations == 2 and replay.outcome == "unverified"
    assert [v.status for v in replay.verifications] == ["fail", "fail"]


def test_invalid_checkpoint_budget_is_rejected_before_kickoff(native):
    adapter = CrewAIAdapter()
    adapter.run(parse_file(EXAMPLE), output_dir="source")
    file = Path("source/run.json")
    data = json.loads(file.read_text())
    data["steps"][0]["cost"]["minutes"] = -1
    file.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="budget"):
        adapter.replay("source", "review", output_dir="bad")
    assert not Path("bad").exists()
