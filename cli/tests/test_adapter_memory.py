"""The adapter memory contract is independent of the two optional SDKs."""
from pathlib import Path

import pytest
from infini.adapter_memory import AdapterMemory
from infini.parse import parse_file
from infini.trace import finalize_trace, new_trace

SIMPLE = Path(__file__).resolve().parents[2] / "tests/conformance/simple-loop/Loopfile.yaml"


@pytest.fixture
def loop():
    return parse_file(SIMPLE)


def run(loop, iteration=1, outcome="verified", engine="crewai"):
    trace = new_trace(loop.name, "private prompt", engine)
    trace.iterations = iteration
    finalize_trace(trace, outcome)
    return trace


def test_default_and_explicit_opt_out_do_not_touch_disk(loop, tmp_path):
    memory = AdapterMemory(loop, tmp_path, "crewai")
    memory.remember(run(loop))
    loop.lessons = {"append": True, "path": "notes.jsonl"}
    loop.raw["memory"] = {"persist": False}
    memory = AdapterMemory(loop, tmp_path, "crewai")
    memory.remember(run(loop))
    assert memory.recall() == [] and memory.artifacts() == {}
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("engine", ["crewai", "dapr-agents"])
def test_cross_run_context_and_isolation(loop, tmp_path, engine):
    loop.lessons = {"append": True, "path": "notes/lessons.jsonl"}
    loop.raw["memory"] = {"context_window": 2}
    expected = []
    for i in range(1, 4):
        trace = run(loop, i, engine=engine)
        memory = AdapterMemory(loop, tmp_path, engine)
        memory.remember(trace)
        expected.append(trace.lessons[-1])
    memory.remember(run(loop, 4, "budget_exceeded", engine))
    assert AdapterMemory(loop, tmp_path, engine).recall() == expected[-2:]
    assert AdapterMemory(loop, tmp_path, "other").recall() == []
    loop.raw["memory"]["context_window"] = 0
    assert AdapterMemory(loop, tmp_path, engine).recall() == []
    loop.raw["memory"]["context_window"] = 2
    loop.version = "1.1.0"
    assert AdapterMemory(loop, tmp_path, engine).recall() == []
    loop.version = "1.0.0"
    loop.name = "other"
    assert AdapterMemory(loop, tmp_path, engine).recall() == []


def test_store_only_declared_and_selected_outputs(loop, tmp_path):
    loop.raw["memory"] = {"persist": True, "artifacts": ["greeting.txt", "unused"]}
    outputs = {"s1": {"greeting.txt": "hello", "unused": "private"}, "x": {"other": "private"}}
    memory = AdapterMemory(loop, tmp_path, "dapr-agents")
    trace = run(loop, engine="dapr-agents")
    memory.remember(trace, outputs)
    assert "private" not in memory.path.read_text()
    assert "hello" not in trace.lessons[0]
    assert memory.artifacts() == {"s1": {"greeting.txt": "hello"}}
    loop.raw["memory"]["artifacts"] = []
    assert AdapterMemory(loop, tmp_path, "dapr-agents").artifacts() == {}


@pytest.mark.parametrize("path", ["../outside", "/absolute", ""])
def test_invalid_lesson_path_rejected(loop, tmp_path, path):
    loop.lessons = {"append": True, "path": path}
    with pytest.raises(ValueError, match="LESSONS.path"):
        AdapterMemory(loop, tmp_path, "crewai")
    assert not list(tmp_path.iterdir())
