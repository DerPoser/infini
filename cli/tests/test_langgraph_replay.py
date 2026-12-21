"""Offline LangGraph replay through the public SDK and shared replay entry point."""
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from infini.cli import cli
from infini.langgraph_adapter import LangGraphAdapter
from infini.parse import parse_file
from infini.replay import replay
from infini.trace import load_trace

LOOPS = Path(__file__).resolve().parents[2] / "tests" / "conformance"


@pytest.fixture
def source(tmp_path):
    loop = parse_file(LOOPS / "parallel-loop/Loopfile.yaml")
    folder = tmp_path / "original"
    LangGraphAdapter().run(loop, output_dir=folder, verbose=False)
    return folder / "run.json"


def test_suffix_inputs_and_nested_replay(source, tmp_path):
    before = source.read_bytes()
    adapter = LangGraphAdapter()
    with patch.object(adapter, "_mock_execute_node", wraps=adapter._mock_execute_node) as execute:
        result = adapter.replay(source, "s2b", {"produces": ["revised.json"]}, tmp_path / "edit")
    assert [call.args[0]["id"] for call in execute.call_args_list] == ["s2b", "s2c", "s3"]
    assert execute.call_args_list[0].args[0]["inputs"] == {"s1": ["input.json"]}
    merged = {"s2a": ["a.json"], "s2b": ["revised.json"], "s2c": ["c.json"]}
    assert execute.call_args_list[-1].args[0]["inputs"] == merged
    assert result.budget["spent_tokens"] == sum(s.cost["tokens"]["total"] for s in result.steps)
    second = replay(tmp_path / "edit", "s3", output_dir=tmp_path / "second")
    assert second.steps[0].extensions["inputs"] == merged
    assert second.replay_of == str(tmp_path / "edit/run.json")
    assert second.loopfile_hash == load_trace(source)["loopfile_hash"]
    assert source.read_bytes() == before


def test_frozen_is_exact_free_and_offline(source, tmp_path):
    original = load_trace(source)
    with (
        patch.object(LangGraphAdapter, "_mock_execute_node", side_effect=AssertionError),
        patch.object(LangGraphAdapter, "_get_llm_provider", side_effect=AssertionError),
        patch("infini.replay.mock_execute", side_effect=AssertionError),
    ):
        result = replay(source, freeze_model_calls=True, output_dir=tmp_path / "copy")
    assert result.to_dict()["steps"] == original["steps"]
    assert not any(result.budget.values())
    assert result.replay_from_step == "s1"
    assert result.to_dict() == load_trace(tmp_path / "copy/run.json")


def test_mutations_can_change_verdict_and_cost(source, tmp_path):
    changes = {"action": "preview", "model_tier": "opus", "produces": []}
    edited = replay(source, "s3", mutations=changes, output_dir=tmp_path / "edit")
    assert edited.outcome == "unverified"
    assert edited.verifications[0].status == "fail"
    assert edited.steps[0].action == "preview"
    assert edited.budget["spent_dollars"] > load_trace(source)["steps"][-1]["cost"]["dollars"]
    assert edited.extensions["mutations"] == changes


@pytest.mark.parametrize("frozen", [False, True])
def test_prefix_counts_toward_limit_without_double_charge(tmp_path, frozen):
    loop = parse_file(LOOPS / "parallel-loop/Loopfile.yaml")
    adapter = LangGraphAdapter()
    first = adapter.run(loop, output_dir=tmp_path / "measure", verbose=False)
    first_two = sum(s.cost["tokens"]["total"] for s in first.steps[:2])
    loop.budget.tokens = first_two
    source = tmp_path / "limited"
    run = adapter.run(loop, output_dir=source, verbose=False)
    result = replay(source, "s2a", output_dir=tmp_path / "replay", freeze_model_calls=frozen)
    assert run.outcome == result.outcome == "budget_exceeded"
    assert [s.id for s in result.steps] == ["s2a"]
    assert result.budget["spent_tokens"] == (0 if frozen else run.steps[1].cost["tokens"]["total"])
    assert result.verifications == []


@pytest.mark.parametrize("missing", ["extensions", "nodes", "spent", "verify", "outputs", "limits"])
def test_missing_checkpoint_is_an_actionable_cli_error(source, tmp_path, missing):
    data = load_trace(source)
    target = data if missing == "extensions" else data["extensions"]["langgraph"]
    del target[missing]
    source.write_text(json.dumps(data))
    dest = tmp_path / "partial"
    result = CliRunner().invoke(cli, ["replay", str(source), "--step", "s3", "-o", str(dest)])
    assert result.exit_code == 1
    assert "LangGraph" in result.output
    assert not dest.exists()


@pytest.mark.parametrize("options", [
    {"from_step": "missing"},
    {"mutations": {"model_tier": "opus"}, "freeze_model_calls": True},
    {"mutations": {"unknown": "value"}},
    {"mutations": {"produces": "not a list"}},
])
def test_invalid_request_leaves_no_output(source, tmp_path, options):
    dest = tmp_path / "invalid"
    with pytest.raises(ValueError):
        replay(source, output_dir=dest, **options)
    assert not dest.exists()


def test_never_overwrite_an_existing_trace(source, tmp_path, monkeypatch):
    before = source.read_bytes()
    with pytest.raises(ValueError, match="overwrite"):
        replay(source, output_dir=source.parent)
    monkeypatch.chdir(tmp_path)
    for _ in range(2):
        replay(source)
    assert len(list(Path("runs").glob("replay-s1*/run.json"))) == 2
    assert source.read_bytes() == before


def test_checkpoint_omits_non_execution_data(tmp_path):
    loop = parse_file(LOOPS / "simple-loop/Loopfile.yaml")
    loop.objective = "omitted-objective"
    loop.tools = [{"env": {"TOKEN": "omitted-value"}}]
    loop.budget.wallet_address = "omitted-address"
    LangGraphAdapter().run(loop, output_dir=tmp_path, verbose=False)
    assert "omitted-" not in (tmp_path / "run.json").read_text()


def test_dependency_order_and_cycles(tmp_path):
    loop = parse_file(LOOPS / "parallel-loop/Loopfile.yaml")
    loop.steps.reverse()
    adapter = LangGraphAdapter()
    trace = adapter.run(loop, output_dir=tmp_path, verbose=False)
    assert trace.steps[-1].id == "s3"
    assert trace.steps[0].id == "s1"
    loop.steps[-1].depends_on = ["s3"]
    with pytest.raises(ValueError, match="cycle"):
        adapter.run(loop, output_dir=tmp_path / "cycle", verbose=False)


def test_reference_replay_stays_on_reference_engine(tmp_path):
    from infini.engine import run

    loop = parse_file(LOOPS / "simple-loop/Loopfile.yaml")
    run(loop, mock=True, deterministic=True, output_dir=tmp_path / "source", verbose=False)
    result = replay(tmp_path / "source", output_dir=tmp_path / "again")
    assert result.engine["type"] == "infini-reference-replay"


def test_replay_is_stable_across_python_processes(source, tmp_path):
    src = str(Path(__file__).resolve().parents[1] / "src")
    target = tmp_path / "independent"
    env = dict(os.environ, PYTHONHASHSEED="734",
               PYTHONPATH=os.pathsep.join([src, os.environ.get("PYTHONPATH", "")]))
    subprocess.run(
        [sys.executable, "-m", "infini", "replay", str(source), "-o", str(target)],
        check=True, env=env, cwd=tmp_path, capture_output=True,
    )
    before = load_trace(source)["steps"]
    after = load_trace(target / "run.json")["steps"]
    assert [s["cost"] for s in after] == [s["cost"] for s in before]


def test_frozen_cannot_invent_missing_steps(source, tmp_path):
    truncated = load_trace(source)
    truncated["steps"].pop()
    source.write_text(json.dumps(truncated))
    with pytest.raises(ValueError, match="Missing frozen"):
        replay(source, freeze_model_calls=True, output_dir=tmp_path / "incomplete")
    assert not (tmp_path / "incomplete").exists()


def test_live_or_legacy_trace_never_calls_a_provider(source, tmp_path):
    data = load_trace(source)
    data["extensions"]["langgraph"]["mode"] = "live"
    source.write_text(json.dumps(data))
    with (
        patch.object(LangGraphAdapter, "_get_llm_provider", side_effect=AssertionError),
        patch("infini.replay.mock_execute", side_effect=AssertionError),
        pytest.raises(ValueError, match="--mock"),
    ):
        replay(source, output_dir=tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()
