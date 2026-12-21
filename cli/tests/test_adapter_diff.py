"""Adapter DIFF compares parsed semantics, including edits made in memory."""

from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from infini.adapter_diff import diff
from infini.parse import parse, parse_file

SIMPLE = Path(__file__).resolve().parents[2] / "tests/conformance/simple-loop/Loopfile.yaml"


@pytest.fixture
def loop():
    return parse_file(SIMPLE)


def test_yaml_format_and_agent_order_are_irrelevant(loop):
    other = parse(yaml.safe_dump(loop.raw))
    other.agents.reverse()
    assert diff(loop, other).changes == ()
    assert "No semantic changes" in diff(loop, other).to_markdown()


def test_added_step_and_checks_then_removed(loop):
    other = deepcopy(loop)
    step = deepcopy(other.steps[0])
    step.id = "extra"
    other.steps.append(step)
    other.verify.semantic.append("judge:quality>=80")
    assert diff(loop, other).classification == "additive"
    assert diff(other, loop).classification == "breaking"
    assert "STEPS.extra" in diff(loop, other).to_markdown()


def test_report_covers_all_sections_and_ranks_changes(loop):
    other = deepcopy(loop)
    other.verify.confidence_threshold += 1
    other.budget.tokens = 100
    assert diff(loop, other).classification == "compatible"
    other.steps[0].action = "new action"
    other.agents[0].model_tier = "other"
    other.stop_when[-1] = "iterations>=1"
    other.objective = "Revised objective"
    result = diff(loop, other)
    assert result.classification == "breaking"
    for path in ("OBJECTIVE", "AGENTS.builder.model_tier", "STEPS.s1.action",
                 "VERIFY.confidence_threshold", "BUDGET.tokens", "STOP_WHEN"):
        assert path in result.to_markdown()


def test_raw_only_fields_are_detected_without_echoing_content(loop):
    raw = deepcopy(loop.raw)
    raw["STEPS"][0]["command"] = "private command"
    raw["AGENTS"][0]["prompt"] = "private prompt"
    raw["memory"] = {"persist": True}
    report = diff(loop, parse(yaml.safe_dump(raw))).to_markdown()
    assert "STEPS.s1.command" in report and "AGENTS.builder.prompt" in report
    assert "memory" in report and "private" not in report


def test_order_change_and_duplicate_ids(loop):
    second = deepcopy(loop.steps[0])
    second.id = "parallel"
    loop.steps.append(second)
    other = deepcopy(loop)
    other.steps.reverse()
    assert "execution order" in diff(loop, other).to_markdown()
    other.steps.append(second)
    with pytest.raises(ValueError, match="Duplicate STEPS"):
        diff(loop, other)
