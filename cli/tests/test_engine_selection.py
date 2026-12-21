"""Engine dispatch must be observable even without installing the CrewAI extra."""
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
ADAPTER = ROOT / "adapters/crewai"


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("INFINI_DB_PATH", str(tmp_path / "test.db"))
    case_dir = tmp_path / "suite" / "simple"
    case_dir.mkdir(parents=True)
    (case_dir / "Loopfile.yaml").write_bytes(SIMPLE.read_bytes())
    return case_dir / "expected.json"


@pytest.fixture
def crew(monkeypatch):
    """Catch fallback to the reference runner and exercise actual CLI plumbing."""
    calls = []

    class Adapter:
        engine_type = "crewai"

        def run(self, lf, *, mock, output_dir, max_iterations, verbose):
            assert mock
            calls.append(lf.name)
            trace = new_trace(lf.name, "", self.engine_type)
            trace.iterations = 1
            add_step(trace, "s1", "greet", "builder", "write_greeting", ["greeting.txt"], tokens_in=1)
            finalize_trace(trace, "verified")
            save_trace(trace, Path(output_dir) / "run.json")
            return trace

    def unexpected(*args, **kwargs):
        pytest.fail("unexpected reference run or telemetry")

    monkeypatch.setattr(engine, "run", unexpected)
    monkeypatch.setattr("infini.cli.emit_run_telemetry", unexpected)
    monkeypatch.setitem(sys.modules, "infini.crewai_adapter", SimpleNamespace(CrewAIAdapter=Adapter))
    return Adapter, calls


RUN = ["run", str(SIMPLE), "--engine", "crewai"]
CHECK = ["conformance", "suite", "--engine", "crewai"]
CERTIFY = ["certify", str(ADAPTER), "--conformance-dir", "suite", "-o", "reports"]


def test_crewai_routes_all_three_commands(case, crew):
    _, calls = crew
    for cmd in (RUN, CHECK, CERTIFY, [*CERTIFY, "--engine", "crewai"]):
        result = CliRunner().invoke(cli, [*cmd, "--mock"])
        assert result.exit_code == 0, (result.output, result.exception)
    assert calls == ["simple-loop"] * 4
    report = json.loads(Path("reports/crewai.json").read_text())
    assert report["engine"] == "crewai"
    assert report["conformance_results"][0]["status"] == "pass"


@pytest.mark.parametrize("cmd", [RUN, CHECK, CERTIFY])
def test_wrong_trace_engine_is_an_error(case, crew, cmd):
    adapter, _ = crew
    adapter.engine_type = "infini-reference"
    result = CliRunner().invoke(cli, cmd)
    assert result.exit_code != 0
    assert "infini-reference" in result.output


@pytest.mark.parametrize("cmd", [RUN, CHECK, CERTIFY])
def test_crewai_rejects_live_and_missing_dependency(case, monkeypatch, cmd):
    monkeypatch.setitem(sys.modules, "crewai", None)
    live = CliRunner().invoke(cli, [*cmd, "--live"])
    assert live.exit_code != 0
    assert "--mock" in live.output
    missing = CliRunner().invoke(cli, [*cmd, "--mock"])
    assert missing.exit_code != 0
    assert "[crewai]" in missing.output
    assert "Traceback" not in missing.output
    assert not list(Path("runs").rglob("run.json"))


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
def test_reports_check_the_same_expectations(case, crew, expected, reason):
    case.write_text(expected)
    for cmd in (CHECK, CERTIFY):
        result = CliRunner().invoke(cli, cmd)
        assert result.exit_code != 0
        assert reason in result.output
    row, = json.loads(Path("reports/crewai.json").read_text())["conformance_results"]
    assert row["status"] == "fail"
    assert reason in row["detail"]


def test_invalid_engine_and_empty_suite_do_not_pass(case, crew):
    for cmd in (["conformance", "suite", "--engine", "unknown"], [*CERTIFY, "--engine", "infini"]):
        result = CliRunner().invoke(cli, cmd)
        assert result.exit_code != 0
        assert "engine" in result.output.lower()
    (case.parent / "Loopfile.yaml").unlink()
    for cmd in (CHECK, CERTIFY):
        result = CliRunner().invoke(cli, cmd)
        assert result.exit_code != 0
        assert "No conformance" in result.output
    assert not crew[1]


@pytest.mark.parametrize("flags", [["--plan"], ["--work-dir", "."]])
def test_unsupported_crewai_modes_cannot_fallback(case, crew, flags):
    result = CliRunner().invoke(cli, [*RUN, *flags])
    assert result.exit_code != 0
    assert flags[0] in result.output
    assert not crew[1]


def test_an_all_skipped_certification_does_not_pass(case, crew):
    case.write_text('{"required_capabilities":["not_available"]}')
    result = CliRunner().invoke(cli, CERTIFY)
    assert result.exit_code != 0
    row, = json.loads(Path("reports/crewai.json").read_text())["conformance_results"]
    assert row["status"] == "skip"
    assert not crew[1]


@pytest.mark.parametrize("engine_name", ["infini", "reference"])
def test_reference_aliases_are_still_supported(case, engine_name):
    result = CliRunner().invoke(cli, ["conformance", "suite", "--engine", engine_name])
    assert result.exit_code == 0, result.output
    trace = json.loads(Path("runs/conformance/simple/run.json").read_text())
    assert trace["engine"]["type"] == "infini-reference"


def test_named_variant_uses_manifest_runtime(case, crew):
    adapter = Path("variant")
    adapter.mkdir()
    (adapter / "adapter.yaml").write_text(
        "adapter: {name: local-crew}\nengine: {type: crewai}\n"
        "capabilities: {parse_loopfile: true, run_loop: true}\n"
    )
    cmd = ["certify", str(adapter), *CERTIFY[2:]]
    result = CliRunner().invoke(cli, cmd)
    assert result.exit_code == 0, result.output
    report = json.loads(Path("reports/local-crew.json").read_text())
    assert report["engine"] == "crewai"
    assert CliRunner().invoke(cli, [*cmd, "--engine", "reference"]).exit_code != 0
    assert crew[1] == ["simple-loop"]


def test_conflicting_crewai_manifest_fails_before_execution(case, crew):
    adapter = Path("conflicting")
    adapter.mkdir()
    (adapter / "adapter.yaml").write_text(
        "adapter: {name: crewai}\nengine: {type: reference}\n"
        "capabilities: {parse_loopfile: true}\n"
    )
    result = CliRunner().invoke(cli, ["certify", str(adapter), *CERTIFY[2:]])
    assert result.exit_code != 0
    assert "incompatible engine" in result.output
    assert not crew[1]
    assert not Path("reports/crewai.json").exists()
