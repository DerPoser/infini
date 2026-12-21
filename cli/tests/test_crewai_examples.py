"""Reproduce the three documented input checks with real offline crews."""

import json
import runpy
import socket
from importlib.util import find_spec
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parents[2] / "adapters/crewai/examples"


@pytest.mark.parametrize(
    "workflow,old,new,allowed,changed,unchanged,unexpected",
    [
        ("crewai", "version: 1.0.0", "version: 1.0.1", [], [], ["draft"], []),
        (
            "incident-handoff", "extract_timeline", "extract_utc_timeline",
            ["--allow", "timeline"], ["handoff", "timeline"], [], ["handoff"],
        ),
        (
            "release-review", "depends_on: [errors, latency]", "depends_on: [errors]",
            [], ["review"], ["errors", "latency"], ["review"],
        ),
    ],
)
def test_documented_impact(
    workflow, old, new, allowed, changed, unchanged, unexpected, tmp_path, monkeypatch, capsys
):
    if find_spec("crewai") is None:
        pytest.skip("install the crewai extra for native runtime checks")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    def unexpected_connection(*args, **kwargs):
        pytest.fail("the examples must run offline")

    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
    baseline = EXAMPLES / f"{workflow}-loop.yaml"
    candidate = tmp_path / "candidate.yaml"
    source = baseline.read_text(encoding="utf-8")
    assert source.count(old) == 1
    candidate.write_text(source.replace(old, new), encoding="utf-8")
    main = runpy.run_path(str(EXAMPLES / "impact.py"))["main"]
    args = [str(baseline), str(candidate), *allowed]
    assert main(args) == int(bool(unexpected))
    assert json.loads(capsys.readouterr().out) == {
        "status": "unexpected" if unexpected else "ok",
        "changed": changed,
        "unchanged": unchanged,
        "unexpected": unexpected,
        "added": [],
        "removed": [],
    }
