"""The Hermes route must be opt-in, observable and independent of provider credentials."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from click.testing import CliRunner
from infini.cli import cli

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "adapters/hermes/examples/local-brief.yaml"
CASES = sorted((ROOT / "tests/conformance").glob("*/Loopfile.yaml"))


def reply(text="Saturday, 10 AM", **overrides):
    data = {"output": text, "tokens_in": 21, "tokens_out": 9, "dollars": 0}
    return subprocess.CompletedProcess([], 0, json.dumps(data | overrides), "")


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("INFINI_HERMES_BASE_URL", "http://127.0.0.1:8080/v1")
    monkeypatch.setenv("INFINI_HERMES_MODEL", "tiny")
    monkeypatch.setenv("OPENAI_API_KEY", "do-not-inherit")
    monkeypatch.setattr(
        "infini.cli.emit_run_telemetry", lambda *a: pytest.fail("telemetry")
    )
    runner = CliRunner()
    data = yaml.safe_load(EXAMPLE.read_text())
    worker = Mock(return_value=reply())
    monkeypatch.setattr(subprocess, "run", worker)

    def invoke(*args, expected=0):
        Path("case.yaml").write_text(yaml.safe_dump(data))
        result = runner.invoke(
            cli, ["run", "case.yaml", "-e", "hermes", "-o", "out", *args]
        )
        assert result.exit_code == expected, (result.output, result.exception)
        trace = json.loads(Path("out/run.json").read_text())
        assert trace["engine"]["type"] == "hermes"
        return trace

    return data, worker, invoke


@pytest.mark.parametrize("case", CASES, ids=[c.parent.name for c in CASES])
def test_offline_corpus(case, job):
    data, worker, invoke = job
    data.clear()
    data.update(yaml.safe_load(case.read_text()))
    trace = invoke("--mock")
    assert trace["extensions"]["hermes"]["mode"] == "mock"
    assert trace["steps"]
    worker.assert_not_called()


def test_default_is_offline(job, monkeypatch):
    _, worker, invoke = job
    monkeypatch.delenv("INFINI_HERMES_MODEL")
    assert invoke()["extensions"]["hermes"]["mode"] == "mock"
    worker.assert_not_called()


def test_real_route_forwards_direct_dependencies_only(job):
    data, worker, invoke = job
    data["STEPS"].reverse()
    data["STEPS"].insert(
        0, {"id": "other", "name": "Other", "uses": "editor", "action": "unrelated"}
    )
    worker.side_effect = [
        reply("unrelated"),
        reply("Grüße\n10 AM"),
        reply("Open at 10"),
    ]
    trace = invoke("--live", "--otel", "--sign")
    assert trace["outcome"] == "verified"
    assert trace["extensions"]["hermes"]["mode"] == "live"
    assert trace["budget"]["spent_tokens"] == 90
    assert [s["id"] for s in trace["steps"]] == ["other", "draft", "notice"]
    step = trace["steps"][-1]
    assert step["extensions"]["hermes"]["output"] == "Open at 10"
    assert (Path("out") / step["artifacts"][0]).read_text() == "Open at 10"
    assert Path("out/otel-trace.json").exists()
    assert worker.call_count == 3
    args, kw = worker.call_args
    prompt = json.loads(kw["input"])
    assert prompt["dependencies"] == {"draft": "Grüße\n10 AM"}
    assert prompt["objective"] == data["OBJECTIVE"]
    assert prompt["instruction"] == data["AGENTS"][0]["prompt"]
    assert prompt["action"] == data["STEPS"][1]["action"]
    assert not kw.get("shell") and "OPENAI_API_KEY" not in kw["env"]
    assert "Grüße" not in repr(args) and 0 < kw["timeout"] <= 180


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError(),
        subprocess.TimeoutExpired([], 1),
        subprocess.CompletedProcess([], 1, "secret text", "secret text"),
        subprocess.CompletedProcess([], 0, "noise", ""),
        reply(" "),
        reply(tokens_in=-1),
        reply(dollars=float("nan")),
    ],
)
def test_failure_never_verifies_or_continues(job, failure):
    _, worker, invoke = job
    worker.side_effect = [failure]
    trace = invoke("--live", expected=1)
    assert trace["outcome"] in ("error", "budget_exceeded")
    assert trace["extensions"]["hermes"]["error"]
    assert [s["status"] for s in trace["steps"]] == ["failed"]
    assert "secret text" not in json.dumps(trace)
    assert trace["steps"][0]["artifacts"] == []
    assert not trace["verifications"]
    assert worker.call_count == 1


@pytest.mark.parametrize(
    "variant",
    [
        "cycle",
        "unknown",
        "duplicate",
        "escape",
        "command",
        "tools",
        "shell-check",
        "no-model",
        "remote",
        "agent",
    ],
)
def test_invalid_plan_never_starts_hermes(job, variant, monkeypatch):
    data, worker, invoke = job
    first, last = data["STEPS"]
    if variant == "cycle":
        first["depends_on"] = ["notice"]
    elif variant == "unknown":
        first["depends_on"] = ["missing"]
    elif variant == "duplicate":
        last["id"] = "draft"
    elif variant == "agent":
        first["uses"] = "missing"
    elif variant == "escape":
        last["produces"] = ["../outside.txt"]
    elif variant == "command":
        last["command"] = "pwd"
    elif variant == "tools":
        data["AGENTS"][0]["tools"] = ["shell"]
    elif variant == "shell-check":
        data["VERIFY"]["syntactic"] = ["pwd:exit_zero"]
    elif variant == "no-model":
        monkeypatch.delenv("INFINI_HERMES_MODEL")
    elif variant == "remote":
        monkeypatch.setenv("INFINI_HERMES_BASE_URL", "https://example.org/v1")
    trace = invoke("--live", expected=1)
    assert trace["outcome"] == "error"
    worker.assert_not_called()


@pytest.mark.parametrize("change", ["tokens", "dollars", "stop"])
def test_cost_brakes_before_next_step(job, change):
    data, worker, invoke = job
    if change == "tokens":
        data["BUDGET"]["tokens"] = 30
    elif change == "dollars":
        worker.return_value = reply(dollars=1)
    else:
        data["STOP_WHEN"].append("tokens>=29")
    trace = invoke("--live", expected=1)
    assert trace["outcome"] == "budget_exceeded"
    assert trace["budget"]["spent_tokens"] == 30
    assert worker.call_count == 1


def test_verification_reads_fresh_output_and_honors_iteration_cap(job):
    data, worker, invoke = job
    data["VERIFY"]["syntactic"] = ["notice.txt:contains:closed"]
    data["STOP_WHEN"] = ["iterations>=3"]
    trace = invoke("--live", "--max-iterations", "2", expected=1)
    assert trace["outcome"] == "unverified"
    assert trace["iterations"] == 2
    assert worker.call_count == 4
    assert [v["status"] for v in trace["verifications"]] == ["fail", "fail"]
    assert trace["steps"][1]["artifacts"] != trace["steps"][3]["artifacts"]


def test_prompt_is_part_of_live_identity(job):
    data, _, invoke = job
    before = invoke("--live")
    data["AGENTS"][0]["prompt"] = "Write in German."
    after = invoke("--live")
    assert before["loopfile_hash"] != after["loopfile_hash"]


@pytest.mark.parametrize("command", ["certify", "conformance"])
def test_corpus_commands_are_explicitly_offline(command, job):
    _, worker, _ = job
    path = ROOT / ("adapters/hermes" if command == "certify" else "tests/conformance")
    args = [command, str(path), "--engine", "hermes"]
    if command == "certify":
        args += ["-o", "certification"]
    runner = CliRunner()
    assert runner.invoke(cli, args + ["--live"]).exit_code == 2
    result = runner.invoke(cli, args + ["--mock"])
    assert result.exit_code == 0, (result.output, result.exception)
    traces = list(Path("runs").rglob("run.json"))
    assert len(traces) == len(CASES)
    for path in traces:
        trace = json.loads(path.read_text())
        assert trace["engine"]["type"] == "hermes"
        assert trace["extensions"]["hermes"]["executor"] == "infini-reference"
        assert trace["outcome"] == "verified"
    worker.assert_not_called()


@pytest.mark.parametrize(
    "flag", ["failed", "partial", "interrupted", "incomplete", "tools"]
)
def test_worker_rejects_text_on_runtime_failure(flag, monkeypatch, capsys):
    import io
    import sys
    from types import SimpleNamespace

    from infini import _hermes_worker

    result = {
        "completed": flag != "incomplete",
        "final_response": "synthetic error message",
        flag: True,
    }
    agent = Mock(tools=["shell"] if flag == "tools" else [])
    agent.run_conversation.return_value = result
    factory = Mock(return_value=agent)
    monkeypatch.setitem(sys.modules, "run_agent", SimpleNamespace(AIAgent=factory))
    monkeypatch.setenv("INFINI_HERMES_BASE_URL", "http://127.0.0.1:8080/v1")
    monkeypatch.setenv("INFINI_HERMES_MODEL", "tiny")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"example")))
    with pytest.raises(RuntimeError):
        _hermes_worker.main()
    agent.close.assert_called_once()
    assert factory.call_args.kwargs["enabled_toolsets"] == []
    assert capsys.readouterr().out == ""


def test_installed_hermes_with_local_model(tmp_path, monkeypatch):
    """Opt in to actual inference only on a configured, unmetered local server."""
    import os

    if os.environ.get("INFINI_TEST_HERMES") != "1":
        pytest.skip("Set INFINI_TEST_HERMES=1 with the hermes extra and local server")
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, ["run", str(EXAMPLE), "-e", "hermes", "--live"])
    assert result.exit_code == 0, result.output
    trace = json.loads(Path("runs/latest/run.json").read_text())
    assert trace["outcome"] == "verified"
    assert trace["extensions"]["hermes"]["mode"] == "live"
    assert [s["id"] for s in trace["steps"]] == ["draft", "notice"]
    assert all(s["extensions"]["hermes"]["output"].strip() for s in trace["steps"])
    notice = trace["steps"][-1]
    path = Path("runs/latest") / notice["artifacts"][0]
    assert path.read_text(encoding="utf-8") == notice["extensions"]["hermes"]["output"]
