"""Check real Dapr registry dispatch, including rejected plans and tool errors."""

import asyncio
import json
from pathlib import Path

import pytest
from infini.dapr_adapter import DaprAgentsAdapter
from infini.parse import ParseError

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "adapters/dapr-agents/examples/Loopfile.yaml"


@pytest.fixture
def loop():
    return DaprAgentsAdapter.parse(EXAMPLE.read_text())


@pytest.fixture
def registry():
    pytest.importorskip("dapr_agents")
    from dapr_agents.tool import AgentTool
    from dapr_agents.tool.executor import AgentToolExecutor

    def build(**functions):
        return AgentToolExecutor(
            tools=[
                AgentTool(name=name, func=fn, description="Local test task")
                for name, fn in functions.items()
            ]
        )

    return build


def test_parse_without_dapr(loop):
    assert [s.id for s in loop.steps] == ["orders", "deliveries", "reconcile"]
    with pytest.raises(ParseError) as err:
        DaprAgentsAdapter.parse(EXAMPLE.read_text().replace("dollars: 1", "dollars: -1"))
    assert err.value.errors[0]["path"] == ["BUDGET", "dollars"]


def test_missing_bindings_before_first_call(tmp_path, loop, registry):
    def should_not_run(inputs: dict):
        pytest.fail("registry lookup should not invoke a task")

    adapter = DaprAgentsAdapter(registry(read_orders=should_not_run))
    for fn in (
        adapter.preflight,
        lambda lf: adapter.run(lf, mock=False, output_dir=tmp_path),
    ):
        with pytest.raises(ValueError) as err:
            fn(loop)
        assert "deliveries: no exact binding for 'read_deliveries'" in str(err.value)
        assert "reconcile: no exact binding for 'compare_totals'" in str(err.value)
    assert not (tmp_path / "run.json").exists()


def test_no_fuzzy_match_or_wrong_arguments(loop, registry):
    def ok(inputs: dict):
        return {}

    def wrong(path: str):
        return {}

    executor = registry(readorders=ok, read_deliveries=wrong, compare_totals=ok)
    assert executor.get_tool("read_orders") is not None
    with pytest.raises(ValueError, match="orders: no exact binding.*deliveries: .*inputs"):
        DaprAgentsAdapter(executor).preflight(loop)


def test_wrong_nested_input_rejected_before_first_call(loop, registry):
    def reader(inputs: dict):
        pytest.fail("must reject bad join before reading")

    def join(inputs: dict[str, str]):
        return {}

    executor = registry(read_orders=reader, read_deliveries=reader, compare_totals=join)
    with pytest.raises(ValueError, match="reconcile: .*inputs"):
        DaprAgentsAdapter(executor).preflight(loop)


@pytest.mark.parametrize("problem", ["duplicate", "agent", "dependency", "cycle", "artifact"])
def test_invalid_graph(problem, loop, registry):
    if problem == "duplicate":
        loop.steps[0].id = "deliveries"
    elif problem == "agent":
        loop.steps[1].uses = "unregistered"
    elif problem == "dependency":
        loop.steps[0].depends_on = ["missing"]
    elif problem == "cycle":
        loop.steps[0].depends_on = ["reconcile"]
    else:
        loop.steps[0].produces *= 2
    with pytest.raises(ValueError, match=f"(?i){problem}"):
        DaprAgentsAdapter(registry()).preflight(loop)


def test_native_join_is_order_independent_and_private(loop, registry, tmp_path):
    called = []

    async def left(inputs: dict):
        assert inputs == {}
        called.append("left")
        return {"orders.json": '{"private_count": 3}'}

    def right(inputs: dict):
        assert inputs == {}
        called.append("right")
        return {"deliveries.json": '{"n": 2}'}

    def join(inputs: dict):
        n = json.loads(inputs["orders"]["orders.json"])["private_count"]
        m = json.loads(inputs["deliveries"]["deliveries.json"])["n"]
        inputs["orders"].clear()
        return {"report.json": json.dumps({"difference": n - m})}

    loop.steps.reverse()
    adapter = DaprAgentsAdapter(
        registry(read_orders=left, read_deliveries=right, compare_totals=join)
    )
    assert adapter.preflight(loop)["reconcile"] == "compare_totals"
    assert called == []
    trace = asyncio.run(adapter.arun(loop, output_dir=tmp_path, mock=False))
    assert sorted(called) == ["left", "right"]
    assert trace.steps[-1].id == "reconcile"
    assert trace.outcome == "verified"
    assert adapter.outputs["reconcile"] == {"report.json": '{"difference": 1}'}
    assert adapter.outputs["orders"]["orders.json"]
    assert "private_count" not in (tmp_path / "run.json").read_text()
    assert adapter.inspect(tmp_path).to_dict() == trace.to_dict()
    assert trace.budget["spent_tokens"] == trace.budget["spent_dollars"] == 0


@pytest.fixture
def single(loop):
    loop.steps = loop.steps[:1]
    loop.verify.syntactic = ["orders.json:valid_json"]
    return loop


@pytest.mark.parametrize("bad", [None, {}, {"orders.json": 1}, {"other.json": "1"}])
def test_bad_result_stops_graph(single, registry, tmp_path, bad):
    def invalid(inputs: dict):
        return bad

    adapter = DaprAgentsAdapter(registry(read_orders=invalid))
    with pytest.raises(RuntimeError, match="orders: read_orders"):
        adapter.run(single, output_dir=tmp_path, mock=False)
    trace = adapter.inspect(tmp_path)
    assert trace.outcome == "error"
    assert trace.steps[-1].status == "failed"
    assert not trace.steps[-1].artifacts and not adapter.outputs


def test_tool_error_and_explicit_retry(single, registry, tmp_path):
    calls = []

    def flaky(inputs: dict):
        calls.append(True)
        if len(calls) == 1:
            raise ValueError("transient read failure")
        return {"orders.json": "{}"}

    single.steps[0].retry = {"max": 1}
    adapter = DaprAgentsAdapter(registry(read_orders=flaky))
    trace = adapter.run(single, output_dir=tmp_path, mock=False)
    assert trace.outcome == "verified"
    assert [(s.status, s.retry_attempt) for s in trace.steps] == [
        ("failed", None),
        ("ok", 1),
    ]


def test_mock_never_calls_registered_tools(single, registry, tmp_path):
    def never(inputs: dict):
        pytest.fail("mock must use an isolated registry")

    adapter = DaprAgentsAdapter(registry(read_orders=never))
    trace = adapter.run(single, output_dir=tmp_path)
    assert trace.engine["type"] == "dapr-agents"
    assert trace.extensions["dapr-agents"]["mock"] is True
    assert trace.budget["spent_tokens"] > 0
    assert trace.outcome == "verified"


@pytest.mark.parametrize(
    "limit,unit",
    [
        ("tokens>=1", "tokens"),
        ("cost>=0.001", "dollars"),
        ("minutes>=0.01", "minutes"),
        ("dollars>=0", "dollars"),
    ],
)
def test_budget_blocks_further_dispatch(loop, registry, tmp_path, limit, unit):
    loop.stop_when.append(limit)
    trace = DaprAgentsAdapter().run(loop, output_dir=tmp_path)
    assert trace.outcome == "budget_exceeded"
    assert len(trace.steps) == (0 if limit == "dollars>=0" else 1)
    assert trace.extensions["loop_brakes"]["tripped"] == unit


def test_failed_checks_do_not_use_stale_outputs(single, registry, tmp_path):
    def invalid(inputs: dict):
        return {"orders.json": "invalid"}

    (tmp_path / "orders.json").write_text("{}")
    adapter = DaprAgentsAdapter(registry(read_orders=invalid))
    trace = adapter.run(single, output_dir=tmp_path, mock=False)
    assert trace.outcome == "unverified"
    assert trace.iterations == 1 and trace.verifications[0].status == "fail"
    single.steps[0].action = "missing"
    with pytest.raises(ValueError, match="missing"):
        adapter.run(single, output_dir=tmp_path, mock=False)
    assert not adapter.outputs


def test_missing_registry_and_semantic_check(single, registry, tmp_path):
    def never(inputs: dict):
        pytest.fail("unsupported checks must be rejected before local dispatch")

    single.verify.semantic = ["judge:quality>=98"]
    adapter = DaprAgentsAdapter()
    with pytest.raises(TypeError, match="AgentToolExecutor"):
        adapter.run(single, output_dir=tmp_path, mock=False)
    single.verify.confidence_threshold = 70
    trace = adapter.run(single, output_dir=tmp_path)
    assert trace.outcome == "unverified"
    assert trace.verifications[-1].confidence == 75
    with pytest.raises(ValueError, match="semantic"):
        DaprAgentsAdapter(registry(read_orders=never)).run(single, output_dir=tmp_path, mock=False)


@pytest.mark.parametrize("invalid", ["verification", "stop condition", "shell", "MCP"])
def test_local_features_checked_before_dispatch(single, registry, invalid):
    def never(inputs: dict):
        pytest.fail("unsupported local plan")

    if invalid == "verification":
        single.verify.syntactic = ["orders.json:unsupported"]
    elif invalid == "stop condition":
        single.stop_when.append("predicate:done")
    elif invalid == "shell":
        single.raw["STEPS"][0]["command"] = "unused"
    else:
        single.tools = [{"mcp": "unused"}]
    with pytest.raises(ValueError, match=invalid):
        DaprAgentsAdapter(registry(read_orders=never)).preflight(single)


def test_overlapping_calls_cannot_mix_outputs(single, registry, tmp_path):
    async def read_orders(inputs: dict):
        with pytest.raises(RuntimeError, match="already running"):
            await adapter.arun(single, output_dir=tmp_path)
        return {"orders.json": "{}"}

    adapter = DaprAgentsAdapter(registry(read_orders=read_orders))
    assert adapter.run(single, output_dir=tmp_path, mock=False).outcome == "verified"
    assert adapter.run(single, output_dir=tmp_path).outcome == "verified"


def test_adapter_diff_and_independent_text_checks():
    from copy import deepcopy

    adapter = DaprAgentsAdapter()
    path = Path(__file__).resolve().parents[2] / "tests/conformance/simple-loop/Loopfile.yaml"
    first = adapter.parse(path.read_text())
    changed = deepcopy(first)
    changed.verify.syntactic = ["greeting.txt:contains:hello"]
    assert adapter.diff(first, changed).classification == "breaking"
    assert adapter.verify_artifacts(changed, {"greeting.txt": "hello"}, {"judge:correctness>=80": 90}).all_passed
    assert not adapter.verify_artifacts(changed, {"greeting.txt": "bye"}, {"judge:correctness>=80": 90}).all_passed
