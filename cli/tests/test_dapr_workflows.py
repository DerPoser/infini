"""Release checks execute registered local Dapr tools with real JSON inputs."""

import json
import runpy
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parents[2] / "adapters/dapr-agents/examples"
main = runpy.run_path(str(EXAMPLES / "checks.py"))["main"]


@pytest.fixture
def check(tmp_path, capsys):
    pytest.importorskip("dapr_agents")

    def execute(expected_code, *args):
        assert main(["--output", str(tmp_path), *map(str, args)]) == expected_code
        out, err = capsys.readouterr()
        trace = json.loads((tmp_path / "run.json").read_text())
        assert trace["engine"]["type"] == "dapr-agents"
        assert trace["extensions"]["dapr-agents"]["mock"] is False
        if expected_code == 2:
            assert trace["outcome"] == "error"
            assert "check failed" in err and not out
            return
        assert trace["outcome"] == "verified"
        result = json.loads(out)
        assert result["passed"] is (expected_code == 0)
        return result

    return execute


def test_catalog_differences_and_reordered_translation(check, tmp_path):
    source = EXAMPLES / "en.json"
    assert check(1, "translations", source, EXAMPLES / "de.json") == {
        "passed": False,
        "missing": ["retry"],
        "blank": ["close"],
        "extra": ["cancel"],
    }
    target = tmp_path / "fixed.json"
    target.write_text(
        '{"retry":"Erneut versuchen","close":"Schließen","save":"Speichern"}',
        encoding="utf-8",
    )
    check(0, "translations", source, target)


@pytest.mark.parametrize(
    "data", ['{"a":"one","a":"two"}', '{"save":{"label":"Save"}}', "{}"]
)
def test_invalid_source_catalog(check, tmp_path, data):
    path = tmp_path / "source.json"
    path.write_text(data)
    check(2, "translations", path, EXAMPLES / "de.json")


def test_p95_excludes_one_outlier_in_twenty_and_includes_limit(check):
    args = ["latency", EXAMPLES / "latency-ms.json", "--limit-ms"]
    assert check(0, *args, 250) == {
        "count": 20,
        "p95_ms": 250,
        "limit_ms": 250,
        "passed": True,
    }
    check(1, *args, 249)


@pytest.mark.parametrize("data", ["[]", "[true]", "[-1]", "[100, null]"])
def test_invalid_measurements(check, tmp_path, data):
    path = tmp_path / "measurements.json"
    path.write_text(data)
    check(2, "latency", path, "--limit-ms", 250)
