"""Integration checks with real CrewAI tasks and no provider credentials."""

from __future__ import annotations

import json
import os
import socket
from importlib.util import find_spec
from pathlib import Path

import pytest
from click.testing import CliRunner
from infini import engine
from infini.cli import cli
from infini.crewai_adapter import CrewAIAdapter
from infini.parse import ParseError, parse_file

ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "tests/conformance"
ADAPTER = ROOT / "adapters/crewai"
SIMPLE = SUITE / "simple-loop/Loopfile.yaml"


@pytest.fixture
def offline(monkeypatch, tmp_path):
    if find_spec("crewai") is None:
        pytest.skip("install the crewai extra for native runtime checks")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CREWAI_DISABLE_TELEMETRY", "true")
    monkeypatch.setenv("CREWAI_TRACING_ENABLED", "false")
    monkeypatch.setenv("CREWAI_STORAGE_DIR", str(tmp_path / "existing"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def unexpected(*args, **kwargs):
        pytest.fail("unexpected network, telemetry or reference engine call")

    monkeypatch.setattr(engine, "run", unexpected)
    monkeypatch.setattr("infini.cli.emit_run_telemetry", unexpected)
    monkeypatch.setattr(socket.socket, "connect", unexpected)
    import crewai

    return crewai


def test_native_kickoff_and_trace_for_all_entrypoints(offline, monkeypatch):
    calls = []
    kickoff = offline.Crew.kickoff

    def counted(self, *args, **kwargs):
        calls.append([task.name for task in self.tasks])
        return kickoff(self, *args, **kwargs)

    monkeypatch.setattr(offline.Crew, "kickoff", counted)
    runner = CliRunner()
    result = runner.invoke(
        cli, ["run", str(SIMPLE), "--engine", "crewai", "--mock", "--otel"]
    )
    assert result.exit_code == 0, (result.output, result.exception)
    assert "offline simulation verified" in result.output
    assert calls == [["s1"]]
    assert Path("runs/latest/otel-trace.json").is_file()
    assert CrewAIAdapter().inspect("runs/latest").engine["type"] == "crewai"
    replay = runner.invoke(cli, ["replay", "runs/latest", "--freeze-model-calls", "-o", "replay-result"])
    assert replay.exit_code != 0 and "CrewAI replay is unsupported" in replay.output
    assert not Path("replay-result/run.json").exists()
    cases = sorted(SUITE.glob("*/Loopfile.yaml"))
    for args, base in [
        (["conformance", str(SUITE), "--engine", "crewai"], "runs/conformance"),
        (["certify", str(ADAPTER), "-o", "reports"], "runs/certify/crewai"),
    ]:
        calls.clear()
        result = runner.invoke(cli, [*args, "--mock"])
        assert result.exit_code == 0, (result.output, result.exception)
        assert len(calls) == len(cases)
        for case, ids in zip(cases, calls, strict=True):
            trace = CrewAIAdapter().inspect(Path(base) / case.parent.name)
            assert trace.engine["type"] == "crewai"
            assert trace.engine["version"] == offline.__version__
            assert [s.id for s in trace.steps] == ids
            assert len(ids) == len(parse_file(case).steps)
            assert all(s.status == "ok" for s in trace.steps)
    report = json.loads(Path("reports/crewai.json").read_text())
    assert report["engine"] == "crewai"
    assert all(c["status"] == "pass" for c in report["conformance_results"])
    assert "simulated" in report["notes"][0]


def test_dependencies_affect_join_but_not_siblings(offline, tmp_path):
    adapter = CrewAIAdapter()
    loop = parse_file(ADAPTER / "examples/release-review-loop.yaml")
    loop.steps.insert(0, loop.steps.pop())  # consumer declared before producers

    def run(folder):
        trace = adapter.run(loop, output_dir=tmp_path / folder)
        assert trace == adapter.inspect(tmp_path / folder)
        assert [s.id for s in trace.steps] == ["errors", "latency", "review"]
        assert trace.outcome == "verified"
        return [s.extensions["crewai"]["input_sha256"] for s in trace.steps]

    before = run("before")
    assert run("repeat") == before
    loop.steps[1].action = "changed"
    after = run("after")
    assert before[0] != after[0]
    assert before[1] == after[1]
    assert before[2] != after[2]
    assert os.environ["CREWAI_STORAGE_DIR"] == str(tmp_path / "existing")


@pytest.mark.parametrize("unit", ["dollars", "tokens", "minutes"])
def test_budget_interrupts_native_tasks(offline, unit, tmp_path, monkeypatch):
    loop = parse_file(SUITE / "parallel-loop/Loopfile.yaml")
    setattr(loop.budget, unit, 1 if unit == "tokens" else 0.001)
    seen = []
    execute = offline.Task.execute_sync

    def counted(self, *args, **kwargs):
        seen.append(self.name)
        return execute(self, *args, **kwargs)

    monkeypatch.setattr(offline.Task, "execute_sync", counted)
    trace = CrewAIAdapter().run(loop, output_dir=tmp_path)
    assert seen == ["s1"]
    assert trace.outcome == "budget_exceeded"
    assert trace.extensions["loop_brakes"]["tripped"] == unit
    assert trace == CrewAIAdapter().inspect(tmp_path)
    assert not trace.verifications


@pytest.mark.parametrize("check", ["missing.txt:exists", "judge:correctness>=99"])
def test_verification_can_fail_and_honors_iteration_cap(offline, tmp_path, check):
    loop = parse_file(SIMPLE)
    loop.budget.minutes = 10
    loop.budget.dollars = 10
    if check.startswith("judge:"):
        loop.verify.semantic = [check]
    else:
        loop.verify.syntactic = [check]
    trace = CrewAIAdapter().run(loop, output_dir=tmp_path, max_iterations=4)
    assert trace.outcome == "unverified"
    assert trace.iterations == 2
    assert [v.status for v in trace.verifications if v.check == check] == [
        "fail",
        "fail",
    ]


def test_missing_callbacks_never_produce_a_verified_trace(
    offline, tmp_path, monkeypatch
):
    monkeypatch.setattr(offline.Crew, "kickoff", lambda self: None)
    with pytest.raises(RuntimeError, match="did not complete"):
        CrewAIAdapter().run(parse_file(SIMPLE), output_dir=tmp_path)
    assert CrewAIAdapter().inspect(tmp_path).outcome == "error"


def test_parse_is_available_without_the_extra():
    adapter = CrewAIAdapter()
    assert adapter.parse(SIMPLE.read_text()).name == "simple-loop"
    with pytest.raises(ParseError):
        adapter.parse("name: invalid")


@pytest.mark.parametrize("problem", ["dependency", "cycle", "agent", "duplicate"])
def test_invalid_graph_rejected_before_startup(tmp_path, problem):
    loop = parse_file(SIMPLE)
    if problem == "agent":
        loop.steps[0].uses = "missing"
    elif problem == "duplicate":
        loop.steps.append(loop.steps[0])
    else:
        loop.steps[0].depends_on = ["s1" if problem == "cycle" else "missing"]
    with pytest.raises(RuntimeError, match="unknown|cycle|unique"):
        CrewAIAdapter().run(loop, output_dir=tmp_path)
    assert not (tmp_path / "run.json").exists()


def test_adapter_diff_and_independent_text_checks():
    from copy import deepcopy

    adapter = CrewAIAdapter()
    path = Path(__file__).resolve().parents[2] / "tests/conformance/simple-loop/Loopfile.yaml"
    first = adapter.parse(path.read_text())
    changed = deepcopy(first)
    changed.verify.syntactic = ["greeting.txt:contains:hello"]
    assert adapter.diff(first, changed).classification == "breaking"
    assert adapter.verify_artifacts(changed, {"greeting.txt": "hello"}, {"judge:correctness>=80": 90}).all_passed
    assert not adapter.verify_artifacts(changed, {"greeting.txt": "bye"}, {"judge:correctness>=80": 90}).all_passed
