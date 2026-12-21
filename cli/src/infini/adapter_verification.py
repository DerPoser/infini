"""Verify caller-supplied text and judge scores without a runtime or filesystem."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from statistics import fmean

from .parse import Loopfile


@dataclass(frozen=True)
class CheckResult:
    check: str
    passed: bool
    confidence: float | None = None
    detail: str | None = None


@dataclass(frozen=True)
class VerifyResult:
    syntactic: list[CheckResult]
    semantic: list[CheckResult]
    mean_confidence: float | None
    threshold_met: bool
    all_passed: bool


def _invalid_constant(value: str):
    # Python's JSON decoder also accepts NaN and infinities by default.
    raise ValueError(value)


def _text_check(check: str, artifacts: dict[str, str]) -> CheckResult:
    name, contains, text = check.partition(":contains:")
    if not contains:
        name, _, predicate = check.rpartition(":")
        if predicate not in ("exists", "non_empty", "valid_json"):
            return CheckResult(check, False, detail="unsupported text check")
    value = artifacts.get(name)
    if not name or not isinstance(value, str):
        return CheckResult(check, False, detail="missing or non-text artifact")
    if contains:
        if not text or text not in value:
            return CheckResult(check, False, detail="missing or empty substring")
    elif predicate == "non_empty" and not value.strip():
        return CheckResult(check, False, detail="empty artifact")
    elif predicate == "valid_json":
        try:
            json.loads(value, parse_constant=_invalid_constant)
        except (ValueError, RecursionError):
            return CheckResult(check, False, detail="invalid JSON")
    return CheckResult(check, True)


def _score_check(check: str, score: float | None) -> CheckResult:
    match = re.fullmatch(r"(?:judge|rubric):[^<>=!]+(?:>=([0-9]+(?:\.[0-9]+)?))?", check)
    if not match:
        return CheckResult(check, False, detail="unsupported score check")
    if type(score) not in (int, float) or not 0 <= score <= 100:
        return CheckResult(check, False, detail="expected a score from 0 to 100")
    minimum = float(match[1] or 0)
    return CheckResult(check, score >= minimum, float(score), f"minimum {minimum:g}")


def verify_artifacts(
    loopfile: Loopfile,
    artifacts: dict[str, str],
    semantic_scores: dict[str, float] | None = None,
) -> VerifyResult:
    """Key scores by exact VERIFY strings. Never infer scores from task completion.

    A syntactic-only check has no confidence requirement. A partial set of
    requested scores cannot meet the threshold, even if the threshold is zero.
    """
    rules = loopfile.verify
    scores = semantic_scores or {}
    syntactic = [_text_check(check, artifacts) for check in rules.syntactic]
    semantic = [_score_check(check, scores.get(check)) for check in rules.semantic]
    values = [item.confidence for item in semantic if item.confidence is not None]
    mean = fmean(values) if values and len(values) == len(semantic) else None
    met = not semantic or (mean is not None and mean >= rules.confidence_threshold)
    passed = met and all(item.passed for item in syntactic + semantic)
    return VerifyResult(syntactic, semantic, mean, met, passed)
