"""Exercise the actual LangGraph CLI path for every conformance loop."""
import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner
from infini.cli import cli

CONFORMANCE = Path(__file__).resolve().parents[2] / "tests" / "conformance"
LOOPS = sorted(CONFORMANCE.glob("*/Loopfile.yaml"))


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = str(tmp_path / "infini.db")
    monkeypatch.setenv("INFINI_DB_PATH", db)
    monkeypatch.setattr("infini.db.DEFAULT_DB_PATH", db)
    monkeypatch.setattr("infini.cli.emit_run_telemetry", lambda *args: None)
    return CliRunner()


@pytest.mark.parametrize("loop", LOOPS, ids=lambda path: path.parent.name)
@pytest.mark.parametrize("frozen", [False, True], ids=["resume", "frozen"])
def test_langgraph_replay_cli(loop, frozen, tmp_path, runner):
    source = tmp_path / "source"
    args = ["run", str(loop), "--engine", "langgraph", "--mock", "-o", str(source)]
    result = runner.invoke(cli, args)
    assert result.exit_code == 0, result.output
    trace_path = source / "run.json"
    run = json.loads(trace_path.read_bytes())
    assert run["engine"]["type"] == "langgraph"
    assert run["outcome"] == "verified"
    steps = yaml.safe_load(loop.read_text())["STEPS"]
    assert [s["id"] for s in run["steps"]] == [s["id"] for s in steps]

    # Stale verdicts must not survive replay, even when node responses are frozen.
    trace_path.write_text(json.dumps({**run, "outcome": "unverified", "verifications": []}))
    before = trace_path.read_bytes()
    for index, step in enumerate(run["steps"]):
        output = tmp_path / f"replay-{index}"
        args = ["replay", str(source), "--step", step["id"], "-o", str(output)]
        if frozen:
            args.append("--freeze-model-calls")
        result = runner.invoke(cli, args)
        assert result.exit_code == 0, result.output
        replay = json.loads((output / "run.json").read_bytes())
        assert trace_path.read_bytes() == before
        assert replay["engine"]["type"] == "langgraph"
        assert replay["loopfile_hash"] == run["loopfile_hash"]
        assert replay["replay_of"] == str(trace_path)
        assert replay["replay_from_step"] == step["id"]
        suffix = run["steps"][index:]
        assert [s["id"] for s in replay["steps"]] == [s["id"] for s in suffix]
        assert [s["cost"] for s in replay["steps"]] == [s["cost"] for s in suffix]
        assert replay["outcome"] == "verified"
        assert replay["verifications"] == run["verifications"]


def test_langgraph_budget_exit_preserves_trace(tmp_path, runner):
    loop = yaml.safe_load((CONFORMANCE / "cost-loop" / "Loopfile.yaml").read_text())
    loop["BUDGET"]["dollars"] = 0.001
    (tmp_path / "tiny.yaml").write_text(yaml.safe_dump(loop))
    run = runner.invoke(cli, ["run", "tiny.yaml", "--engine", "langgraph", "--mock", "-o", "src"])
    assert run.exit_code == 1, run.output
    replay = runner.invoke(cli, ["replay", "src", "--step", "s1", "-o", "out"])
    assert replay.exit_code == 1, replay.output
    for folder in ("src", "out"):
        trace = json.loads((tmp_path / folder / "run.json").read_bytes())
        assert trace["outcome"] == "budget_exceeded"
        assert trace["verifications"] == []
