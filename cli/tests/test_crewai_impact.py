"""Exercise the impact check with the native offline CrewAI runtime."""

import json
import runpy
import socket
from importlib.util import find_spec
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parents[2] / "adapters/crewai/examples"
BASE = EXAMPLES / "release-review-loop.yaml"
main = runpy.run_path(str(EXAMPLES / "impact.py"))["main"]


@pytest.fixture
def offline(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    def unexpected(*args, **kwargs):
        pytest.fail("the impact check must run offline")

    monkeypatch.setattr(socket.socket, "connect", unexpected)
    if find_spec("crewai") is None:
        pytest.skip("install the crewai extra for native runtime checks")


def test_change_reaches_join_and_requires_explicit_approval(offline, tmp_path, capsys):
    candidate = tmp_path / "candidate.yaml"
    candidate.write_text(BASE.read_text().replace("check_error_rate", "check_http_errors"))
    args = [str(BASE), str(candidate), "--allow", "errors"]
    assert main(args) == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "unexpected", "changed": ["errors", "review"],
        "unchanged": ["latency"], "added": [], "removed": [], "unexpected": ["review"],
    }
    assert main([*args, "--allow", "review"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok"
    assert not list(tmp_path.rglob("run.json"))


def test_new_and_missing_step_ids(offline, capsys):
    assert main([str(BASE), str(EXAMPLES / "incident-handoff-loop.yaml")]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["added"] == ["handoff", "timeline"]
    assert report["removed"] == ["errors", "latency", "review"]
    assert len(report["unexpected"]) == 5


def test_budget_stop_is_not_a_comparison(offline, tmp_path, capsys):
    candidate = tmp_path / "candidate.yaml"
    candidate.write_text(BASE.read_text().replace("tokens: 20000", "tokens: 1"))
    assert main([str(BASE), str(candidate)]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "error"
    assert "budget_exceeded" in report["reason"]


def test_bad_input_fails_without_crewai(tmp_path, capsys):
    assert main([str(BASE), str(tmp_path / "missing.yaml")]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"
