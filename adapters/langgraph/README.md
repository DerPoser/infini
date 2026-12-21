# INFINI LangGraph adapter

Version 0.2 supports step replay for the offline mock adapter. It translates
a Loopfile to a graph and simulates its nodes locally. No provider, API key
or LangGraph installation is needed for this path.

## Try it

Run from the repository root in an activated virtual environment.

```bash
python -m pip install -e .
infini validate adapters/langgraph/examples/review-loop.yaml
infini run adapters/langgraph/examples/review-loop.yaml --engine langgraph --mock -o runs/original
infini replay runs/original --step review -o runs/resumed
infini replay runs/original/run.json --step review --freeze-model-calls -o runs/frozen
infini inspect runs/resumed
infini diff runs/original/run.json runs/resumed/run.json
```

The resumed trace contains just the review. Its recorded inputs include
`draft.md` from the first step. Both checks for artifact names still pass.
Omit `--step` to replay the entire recorded run. Use a fresh output directory
each time. By default the CLI uses `runs/replay-<step>` and adds a unique
suffix on subsequent runs.

## Change a step

```python
from infini.langgraph_adapter import LangGraphAdapter

result = LangGraphAdapter().replay(
    "runs/original", "review",
    mutations={"model_tier": "opus", "produces": ["notes.json"]},
    output_dir="runs/what-if",
)
assert result.outcome == "unverified"  # review.json is missing
```

The SDK accepts `action`, `model_tier` and `produces` overrides for the
selected node only. They are recorded under `extensions.mutations`. The
Loopfile hash identifies the source definition even with an override.
Frozen replay rejects overrides and reuses the recorded steps exactly,
including timestamps and original per-step cost. It makes no node calls.
Both modes recompute verification.

## Trace and budget semantics

The initial state and ordered graph live under `extensions.langgraph`.
Each recorded step stores dependency inputs, artifact names and cost.
Replay restores the prefix from these records. A resumed trace can itself
be replayed without the original directory. Its `replay_of` points to the
immediate parent and `replay_from_step` identifies the selected node.

The logical budget includes prior steps and stops at the original dollar,
minute or token cap. The new trace's budget reports only the new work.
Frozen playback charges zero and still respects the recorded stopping point.
The CLI exits with status 1 on an unverified or budget-limited replay and
keeps the trace for inspection.

This adapter models artifact names, not file contents. A check ending in
`:exists` looks for a produced artifact name. Other syntactic checks and
semantic confidence remain simulated. No commands from a trace are run.
Replay requires a checkpoint from a new mock run. Older traces and live
provider runs do not have one. Regenerate a mock trace from its Loopfile
before replay. Native live LangGraph checkpoints are outside this adapter.

## Tests

```bash
python -m pytest cli/tests/test_langgraph*.py -q
```

These tests exercise the LangGraph CLI directly on the conformance fixtures.
The general conformance runner currently executes the reference engine.

The graph mapping follows LangGraph's StateGraph architecture.
