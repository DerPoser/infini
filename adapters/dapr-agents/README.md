# Dapr Agents

A receiving clerk gets ten units against an order for ten units. One roller
is missing and there is an extra tray. The [receiving check](examples/README.md)
detects both differences. Its two CSV readers and the comparison run as local
Dapr AgentTools. Removing the comparison tool from the registry stops the run
before either file is read.

See the [three worked examples](examples/README.md) for inventory, translation and latency checks.

## Install and test

From a checkout with Python 3.11–3.13, install the optional extra in a virtual
environment. The base install can still parse Loopfiles without Dapr.

```sh
python -m pip install -e '.[dev,dapr-agents]'
python -m pytest -q cli/tests/test_dapr*.py
infini validate adapters/dapr-agents/examples/Loopfile.yaml
infini run adapters/dapr-agents/examples/Loopfile.yaml --engine dapr-agents --mock
infini conformance tests/conformance --engine dapr-agents --mock
infini certify adapters/dapr-agents --mock -o runs/reports
```

The CLI uses an isolated Dapr AgentToolExecutor and deterministic receipt
tools. Each tool receives only the declared dependencies. Its receipts depend
on the step, agent, action and upstream results. Costs, artifact contents,
citation checks and model scores are simulated. No sidecar, model key or
tool server is needed. A CLI run cannot load Python functions from a Loopfile.

Check `engine.type` in the saved traces. It must say `dapr-agents`.
The nine fixture outcomes and the capability-weighted percentage are separate
metrics. Neither establishes that a distributed workflow was deployed.

## Check a registry without running it

From the repository root, this example identifies both missing bindings.

```python
from pathlib import Path
from dapr_agents.tool import AgentTool
from dapr_agents.tool.executor import AgentToolExecutor
from infini.dapr_adapter import DaprAgentsAdapter

def read_orders(inputs: dict) -> dict:
    """Load orders only if the workflow actually starts."""
    raise AssertionError("Preflight should never call this function")

registry = AgentToolExecutor(tools=[AgentTool.from_func(read_orders)])
adapter = DaprAgentsAdapter(registry)
loop = adapter.parse(Path("adapters/dapr-agents/examples/Loopfile.yaml").read_text())
try:
    adapter.preflight(loop)
except ValueError as exc:
    print(exc)
```

The example prints both missing steps.

```text
deliveries: no exact binding for 'read_deliveries'; reconcile: no exact binding for 'compare_totals'
```

Preflight checks the graph, agent names, declared artifact checks, exact
tool names and the shape of the parent inputs. The SDK's normal lookup
ignores some spelling differences. The adapter requires an exact match.
Only local tools taking a single `inputs: dict` are accepted. Each receives
a mapping from direct parent IDs to dictionaries of artifact names and text.
Return a dictionary with exactly the keys in `produces` and string values.

## Execute registered tools

Use [receiving.py](examples/receiving.py) for a complete application.
Call `adapter.run(loop, mock=False, output_dir=...)` from Python or
`await adapter.arun(...)` in an event loop. Both preflight the full registry.
Use a dedicated instance and output directory for each concurrent run.
Only pass trusted, side-effect-free local tools. They run in your process.
Use idempotent readers because a retry or a failed check can repeat a call.

- Independent branches run sequentially in topological order. Synchronous
  and asynchronous tools share the same interface.
- Local checks support `exists`, `non_empty`, `valid_json` and
  `steps:all_executed`. Local execution rejects semantic judges, MCP
  servers, shell steps and unsupported checks or stop conditions.
- Iteration, cost, token and minute caps apply at step boundaries. A local
  tool is assumed to consume no paid tokens. Wall time is checked between
  calls and cannot interrupt a running synchronous function. Explicit local
  retries use one-second constant, linear or exponential backoff.
- The adapter saves step metadata to `run.json`. Read the returned text
  through `adapter.outputs[step_id][artifact_name]`. Text remains in memory unless explicitly selected for persistence. The adapter never writes to the paths in `produces`.
- `adapter.inspect(run_dir)` checks signatures when present. Durable
  orchestration, live CLI runs and remote agents are outside this adapter.

MIT. Uses the [Dapr Agents Python SDK](https://github.com/dapr/dapr-agents)
(Apache-2.0) as an optional dependency. The registry check addresses the
scenario raised by @Vitorhrds2 in [#29](https://github.com/NickAltstein/infini/issues/29).

## Resume an offline step

Run these commands from the repository root with a fresh output directory.

```bash
infini run adapters/dapr-agents/examples/Loopfile.yaml --engine dapr-agents --mock -o runs/dapr-agents-base
infini replay runs/dapr-agents-base --step reconcile -o runs/dapr-agents-replayed
infini inspect runs/dapr-agents-replayed
```

Replay restores the first occurrence of the chosen step, including earlier
budget consumption and the original lesson context. It recomputes checks
and never appends to the original memory. The destination must be new and
outside the source directory. Use a fresh run for traces created before
checkpoint support. Frozen model calls are unsupported. Dapr restores dependency receipts and emits steps only for the new calls. Runs with real registered tools cannot be replayed. This avoids repeating a real operation or storing its data in a checkpoint.

The Python API accepts optional `action` and `name` edits on the selected
step, for example `adapter.replay("runs/dapr-agents-base", "reconcile", {"action": "recheck"}, output_dir="runs/dapr-agents-edit")`.
Offline traces contain workflow text and task metadata. Keep real inputs private.

## Compare revisions and verify returned data

```python
from copy import deepcopy
from pathlib import Path
from infini.dapr_adapter import DaprAgentsAdapter

adapter = DaprAgentsAdapter()
original = adapter.parse(Path("tests/conformance/verification-loop/Loopfile.yaml").read_text())
candidate = deepcopy(original)
candidate.budget.minutes += 1
print(adapter.diff(original, candidate).to_markdown())
result = adapter.verify_artifacts(original, {"out.json": '{"ok":true}'}, {"judge:correctness>=85": 90})
assert result.all_passed and result.mean_confidence == 90
```

`diff` classifies semantic changes as additive, compatible or breaking.
`verify_artifacts` checks supplied text independently of the simulated run.
It supports `exists`, `non_empty`, `valid_json` and `contains:TEXT`. Pass
measured scores by exact judge or rubric string. Missing scores, unsupported
checks and invalid JSON fail. No files, commands or model providers are used.

## Reuse lessons locally

Add `memory: {persist: true, context_window: 2}` at the top level and rerun
in the same output directory. Verified runs append summaries under
`.infini-memory/dapr-agents/` by workflow name and version. Offline tasks
receive the most recent summaries. Zero disables recall. An explicit
`memory.persist: false` overrides `LESSONS.append`. Only list artifact names
under `memory.artifacts` if their values may be stored locally. Dapr can store the selected local tool outputs as plain text.
To read selected values use `AdapterMemory(loop, output_dir, adapter.name).artifacts()`
from `infini.adapter_memory`.

## Get help

Check the installed runtime and Python version, then run the example in a
fresh directory. Include the failing command, exit code, expected behavior
and a small synthetic Loopfile in [the review](https://github.com/NickAltstein/infini/pull/41)
or [a bug report](https://github.com/NickAltstein/infini/issues/new/choose).
Remove credentials, real data and private paths. For a wrong engine, include
only the `engine` object from the trace. For a replay issue, include the step
ID and whether the original run was offline.
