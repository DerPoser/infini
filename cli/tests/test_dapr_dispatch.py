"""CLI routing contracts that also run without the Dapr Agents extra."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner
from infini import engine
from infini.cli import cli
from infini.trace import add_step, finalize_trace, new_trace, save_trace

ROOT = Path(__file__).resolve().parents[2]
SIMPLE = ROOT / "tests/conformance/simple-loop/Loopfile.yaml"
RUN = ["run", str(SIMPLE), "--engine", "dapr-agents"]
CHECK = ["conformance", "suite", "--engine", "dapr-agents"]
CERTIFY = ["certify", "adapter", "--conformance-dir", "suite", "-o", "reports"]


@pytest.fixture
def case(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected reference run or telemetry")

    monkeypatch.setattr(engine, "run", unexpected)
    monkeypatch.setattr("infini.cli.emit_run_telemetry", unexpected)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("INFINI_DB_PATH", str(tmp_path / "test.db"))
    case_dir = Path("suite/simple")
    case_dir.mkdir(parents=True)
    (case_dir / "Loopfile.yaml").write_bytes(SIMPLE.read_bytes())
    # The folder need not be named like the engine.
    Path("adapter").mkdir()
    Path("adapter/adapter.yaml").write_text(
        "adapter: {name: dapr-agents}\nengine: {type: dapr-agents}\n"
        "capabilities: {parse_loopfile: true, run_loop: true}\n"
    )
    return case_dir / "expected.json"


@pytest.fixture
def dapr(monkeypatch):
    calls = []

    class Adapter:
        engine_type = "dapr-agents"

        def run(self, lf, *, mock, output_dir, max_iterations, verbose):
            assert mock
            calls.append((lf.name, max_iterations))
            trace = new_trace(lf.name, "", self.engine_type)
            trace.iterations = 1
            add_step(trace, "s1", "greet", "builder", "write_greeting", ["greeting.txt"], tokens_in=1)
            finalize_trace(trace, "verified")
            save_trace(trace, Path(output_dir) / "run.json")
            return trace

    monkeypatch.setitem(sys.modules, "infini.dapr_adapter", SimpleNamespace(DaprAgentsAdapter=Adapter))
    return Adapter, calls


def test_dapr_commands_use_one_adapter(case, dapr):
    _, calls = dapr
    for cmd in ([*RUN, "--max-iterations", "2"], CHECK, CERTIFY, [*CERTIFY, "--engine", "dapr-agents"]):
        result = CliRunner().invoke(cli, [*cmd, "--mock"])
        assert result.exit_code == 0, (result.output, result.exception)
    assert calls == [("simple-loop", 2)] + [("simple-loop", 5)] * 3
    report = json.loads(Path("reports/dapr-agents.json").read_text())
    assert report["engine"] == "dapr-agents"
    assert report["conformance_results"][0]["status"] == "pass"


@pytest.mark.parametrize("cmd", [RUN, CHECK, CERTIFY])
def test_wrong_engine_fails(case, dapr, cmd):
    dapr[0].engine_type = "infini-reference"
    result = CliRunner().invoke(cli, cmd)
    assert result.exit_code != 0
    assert "infini-reference" in result.output


@pytest.mark.parametrize("cmd", [RUN, CHECK, CERTIFY])
def test_live_mode_cannot_fallback(case, dapr, cmd):
    result = CliRunner().invoke(cli, [*cmd, "--live"])
    assert result.exit_code != 0
    assert "--mock" in result.output
    assert not dapr[1]


@pytest.mark.parametrize("flags", [["--plan"], ["--work-dir", "."]])
def test_unsupported_modes(case, dapr, flags):
    result = CliRunner().invoke(cli, [*RUN, *flags])
    assert result.exit_code != 0
    assert flags[0] in result.output
    assert not dapr[1]


@pytest.mark.parametrize("expected,reason", [
    ('{"expected_outcome":"budget_exceeded"}', "outcome"),
    ('{"expected_steps":2}', "steps"),
    ('{"min_iterations":2}', "iterations"),
    ('{"max_iterations":0}', "iterations"),
    ('{"expected_verifications":{"syntactic_count":1}}', "syntactic_count"),
    ('{"expected_verifications":{"semantic_count":1}}', "semantic_count"),
    ('{"budget":{"tokens":0}}', "budget"),
    ("{", "expected.json"),
])
def test_same_assertions_in_both_reports(case, dapr, expected, reason):
    case.write_text(expected)
    for cmd in (CHECK, CERTIFY):
        result = CliRunner().invoke(cli, cmd)
        assert result.exit_code != 0
        assert reason in result.output
    row, = json.loads(Path("reports/dapr-agents.json").read_text())["conformance_results"]
    assert row["status"] == "fail"
    assert reason in row["detail"]


def test_mismatched_engine_and_empty_suite_do_not_pass(case, dapr):
    for cmd in (["conformance", "suite", "--engine", "unknown"], [*CERTIFY, "--engine", "infini"]):
        result = CliRunner().invoke(cli, cmd)
        assert result.exit_code != 0
        assert "engine" in result.output.lower()
    case.with_name("Loopfile.yaml").unlink()
    for cmd in (CHECK, CERTIFY):
        result = CliRunner().invoke(cli, cmd)
        assert result.exit_code != 0
        assert "No conformance" in result.output
    assert not dapr[1]


def test_skips_cannot_count_as_success(case, dapr):
    case.write_text('{"required_capabilities":["not_available"]}')
    result = CliRunner().invoke(cli, CERTIFY)
    assert result.exit_code != 0
    row, = json.loads(Path("reports/dapr-agents.json").read_text())["conformance_results"]
    assert row["status"] == "skip"
    assert not dapr[1]


@pytest.mark.parametrize("flags", [[], ["--freeze-model-calls"]])
def test_no_fallback_to_reference_replay(case, dapr, flags):
    runner = CliRunner()
    result = runner.invoke(cli, RUN)
    assert result.exit_code == 0, result.output
    result = runner.invoke(cli, ["replay", "runs/latest", "-o", "replayed", *flags])
    assert result.exit_code != 0
    assert "replay is unsupported" in result.output
    assert not Path("replayed").exists()


def test_engine_type_selects_dapr_even_for_a_named_variant(case, dapr):
    Path("adapter/adapter.yaml").write_text(
        "adapter: {name: local-tools}\nengine: {type: dapr-agents}\n"
        "capabilities: {parse_loopfile: true, run_loop: true}\n"
    )
    result = CliRunner().invoke(cli, CERTIFY)
    assert result.exit_code == 0, result.output
    assert dapr[1] == [("simple-loop", 5)]
    report = json.loads(Path("reports/local-tools.json").read_text())
    assert report["engine"] == "dapr-agents"


def test_conflicting_manifest_is_rejected(case, dapr):
    Path("adapter/adapter.yaml").write_text(
        "adapter: {name: dapr-agents}\nengine: {type: reference}\n"
        "capabilities: {parse_loopfile: true}\n"
    )
    result = CliRunner().invoke(cli, CERTIFY)
    assert result.exit_code != 0
    assert "incompatible engine" in result.output
    assert not dapr[1]


@pytest.mark.parametrize("cmd", [RUN, CHECK, CERTIFY])
def test_uninstalled_extra_is_not_a_reference_pass(case, monkeypatch, cmd):
    for name in list(sys.modules):
        if name.startswith("dapr_agents."):
            monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.setitem(sys.modules, "dapr_agents", None)
    result = CliRunner().invoke(cli, [*cmd, "--mock"])
    assert result.exit_code != 0
    assert "[dapr-agents]" in result.output
    assert "Traceback" not in result.output


def test_installed_extra_runs_the_actual_suite(case):
    pytest.importorskip("dapr_agents")

    suite = ROOT / "tests/conformance"
    runner = CliRunner()
    for args in (
        [*RUN, "--mock", "--otel"],
        ["conformance", str(suite), "--engine", "dapr-agents", "--mock"],
        ["certify", str(ROOT / "adapters/dapr-agents"), "--mock", "-o", "reports"],
    ):
        result = runner.invoke(cli, args)
        assert result.exit_code == 0, (result.output, result.exception)
    exported = json.loads(Path("runs/latest/otel-trace.json").read_text())
    root = exported["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert {"key": "engine.type", "value": {"stringValue": "dapr-agents"}} in root["attributes"]
    assert json.loads(Path("runs/latest/run.json").read_text())["engine"]["type"] == "dapr-agents"
    expected = {p.parent.name for p in suite.glob("*/Loopfile.yaml")}
    report = json.loads(Path("reports/dapr-agents.json").read_text())
    assert {row["test_name"] for row in report["conformance_results"] if row["status"] == "pass"} == expected
    for directory in ("runs/conformance", "runs/certify/dapr-agents"):
        traces = list(Path(directory).glob("*/run.json"))
        assert {p.parent.name for p in traces} == expected
        for trace in traces:
            assert json.loads(trace.read_text())["engine"]["type"] == "dapr-agents"


def test_cli_replays_only_the_dapr_suffix(case):
    pytest.importorskip("dapr_agents")
    runner = CliRunner()
    example = ROOT / "adapters/dapr-agents/examples/Loopfile.yaml"
    result = runner.invoke(cli, ["run", str(example), "--engine", "dapr-agents", "--mock"])
    assert result.exit_code == 0, (result.exception, result.output)
    result = runner.invoke(cli, ["replay", "runs/latest", "--step", "reconcile", "-o", "redo"])
    assert result.exit_code == 0, (result.exception, result.output)
    replayed = json.loads(Path("redo/run.json").read_text())
    assert replayed["engine"]["type"] == "dapr-agents"
    assert [s["id"] for s in replayed["steps"]] == ["reconcile"]
    assert replayed["outcome"] == "verified"
