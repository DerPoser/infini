"""Evidence checks run without optional adapter dependencies."""

from pathlib import Path

import pytest
from infini.adapter_verification import verify_artifacts
from infini.parse import Verify, parse_file

SIMPLE = Path(__file__).resolve().parents[2] / "tests/conformance/simple-loop/Loopfile.yaml"


@pytest.fixture
def loop():
    return parse_file(SIMPLE)


def test_checks_every_text_artifact_in_order(loop):
    checks = [
        "a.json:valid_json", "b:non_empty", "b:exists", "c:contains:sku:42",
        "c:contains:sku:10", "missing:exists", "invalid:valid_json", "nonfinite:valid_json",
    ]
    loop.verify = Verify(checks, [], 0)
    result = verify_artifacts(loop, {
        "a.json": '{"count": 0}', "b": " ", "c": "Order sku:42",
        "invalid": "{", "nonfinite": "[NaN]",
    })
    assert [r.check for r in result.syntactic] == checks
    assert [r.passed for r in result.syntactic] == [True, False, True, True, False, False, False, False]
    assert result.mean_confidence is None and result.threshold_met and not result.all_passed
    loop.verify.syntactic = ["a.json:valid_json"]
    assert verify_artifacts(loop, {"a.json": "[]"}).all_passed


def test_no_files_or_processes(loop, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("verification must use only caller-supplied evidence")

    loop.verify = Verify([f"{SIMPLE}:exists", "echo:exit_zero", "steps:all_executed"], [], 0)
    monkeypatch.setattr("subprocess.run", unexpected)
    monkeypatch.setattr(Path, "read_text", unexpected)
    result = verify_artifacts(loop, {"echo": "PASS"})
    assert all(not r.passed and r.detail for r in result.syntactic)
    assert not result.all_passed


@pytest.mark.parametrize("first,second,met,passed", [
    (80, 90, True, True), (80, 89, False, False), (79, 100, True, False),
])
def test_mean_and_individual_minimum_are_separate(loop, first, second, met, passed):
    checks = ["judge:quality>=80", "rubric:coverage>=70.5"]
    loop.verify = Verify([], checks, 85)
    result = verify_artifacts(loop, {}, {checks[0]: first, checks[1]: second})
    assert [r.confidence for r in result.semantic] == [first, second]
    assert result.mean_confidence == (first + second) / 2
    assert result.threshold_met is met
    assert result.all_passed is passed


@pytest.mark.parametrize("score", [None, False, "99", -1, 101, float("nan"), float("inf")])
def test_invalid_or_missing_scores_prevent_partial_success(loop, score):
    loop.verify = Verify([], ["judge:a", "judge:b"], 0)
    scores = {"judge:a": 100}
    if score is not None:
        scores["judge:b"] = score
    result = verify_artifacts(loop, {}, scores)
    assert [r.passed for r in result.semantic] == [True, False]
    assert result.mean_confidence is None and not result.threshold_met and not result.all_passed
