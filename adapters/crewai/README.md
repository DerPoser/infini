# Run Loopfiles on CrewAI offline

Use this adapter to check how a Loopfile routes work between agents before
connecting a model provider. A native CrewAI crew runs each iteration. A
local `BaseLLM` returns a digest of its actual input, including upstream
task outputs. A change to one branch should affect that branch and its
consumers while leaving independent tasks unchanged.

See the [three worked examples](examples/README.md) for release checks, version changes and incident handoffs.

## Try a release review

From the repository root, use a Python 3.11–3.13 environment.

```bash
python -m pip install -e '.[crewai]'
infini run adapters/crewai/examples/release-review-loop.yaml --engine crewai --mock -o runs/review
infini inspect runs/review
infini conformance tests/conformance --engine crewai --mock
infini certify adapters/crewai --mock -o runs/reports
```

Open `runs/review/run.json`. Look for `engine.type` equal to `crewai`, the
installed version in `engine.version` and three steps. The first two tasks
process independent inputs. The last has both `errors` and `latency` in
`extensions.crewai.depends_on`. Change the error check's action, rerun with
a different output directory and compare each step's `input_sha256` using
the same CrewAI version. Only the latency digest should stay the same.

For smaller examples, [one task](examples/crewai-loop.yaml) checks a single
artifact name and [incident handoff](examples/incident-handoff-loop.yaml)
passes context between two roles.

## What the result means

- Each agent becomes a CrewAI agent. Each step becomes a task with explicit
  context. The crew executes the graph sequentially in dependency order.
  Unknown agents, missing dependencies, cycles and duplicate IDs fail early.
- CrewAI task callbacks write the trace after each completion. INFINI's
  deterministic cost model estimates dollars, minutes and tokens. Reaching
  a ceiling stops the next task. The smaller of the CLI iteration cap and
  `iterations>=N` applies. Numeric `tokens`, `minutes`, `cost` and `dollars`
  stop predicates can lower budget limits.
- A verified run means the offline checks passed. Artifact names must come
  from completed tasks. File contents, judge scores and model costs are
  simulated. No report files named by the Loopfile are written. No browser,
  MCP server, shell command, payment or external model is invoked.
- The adapter supports trace inspection and optional CLI signing and OTel
  export. Native parallel execution, live providers, step retries, hosted
  memory and remote jobs are outside this adapter.
  The CLI rejects `--live`, `--plan` and `--work-dir`.
- The optional dependency loads on execution. Keep the extra installed to
  run the integration checks. The core suite also checks the missing-extra
  error. CrewAI uses temporary storage and telemetry is disabled for this run.

## Reproduce the checks

```bash
python -m pip install -e '.[dev,crewai]'
python -m pytest -q cli/tests/test_engine_selection.py cli/tests/test_crewai_adapter.py
```

The integration test counts real `Crew.kickoff` calls, rejects reference
execution and network connections, and reads back the trace for each fixture.
The local certification tool reports its combined capability score separately
from the number of cases passed.

Based on the [adapter SDK](../../sdk/) and the existing INFINI CrewAI
scaffold. The engine selection issue was reported by @Gingi892 in
[#17](https://github.com/NickAltstein/infini/issues/17). Developed with
OpenAI Codex for DerPoser under the [MIT license](../../LICENSE).

## Check the impact of a Loopfile change in CI

Run the baseline and candidate through the same offline CrewAI installation.
On CI runners with a read-only home, set `HOME` to a writable job directory.
For example, permit an edit to the error check and its downstream review.
An unexpected change to the independent latency check will fail the job.

```bash
examples=adapters/crewai/examples
base="$examples/release-review-loop.yaml"
candidate=$(mktemp)
trap 'rm -f "$candidate"' EXIT
sed 's/check_error_rate/check_http_errors/' "$base" > "$candidate"
python "$examples/impact.py" "$base" "$candidate" --allow errors --allow review
```

Replace the two paths with your own revisions. The command prints one JSON
object listing added, removed, changed and unchanged task IDs. It compares
actual prompt receipts, assigned agents and dependencies across iterations.
It does not compare generated content or every YAML field. Exit 0 means all
observed changes were allowed, 1 means an unexpected change, and 2 means the
comparison could not finish (including a budget stop). Omit all `--allow`
flags to require unchanged task inputs. Temporary traces are discarded.

## Resume an offline step

Run these commands from the repository root with a fresh output directory.

```bash
infini run adapters/crewai/examples/release-review-loop.yaml --engine crewai --mock -o runs/crewai-base
infini replay runs/crewai-base --step review -o runs/crewai-replayed
infini inspect runs/crewai-replayed
```

Replay restores the first occurrence of the chosen step, including earlier
budget consumption and the original lesson context. It recomputes checks
and never appends to the original memory. The destination must be new and
outside the source directory. Use a fresh run for traces created before
checkpoint support. Frozen model calls are unsupported. CrewAI reconstructs the earlier task outputs from their input digests. The replay trace includes those steps and records their count in `extensions.crewai.restored`.

The Python API accepts optional `action` and `name` edits on the selected
step, for example `adapter.replay("runs/crewai-base", "review", {"action": "recheck"}, output_dir="runs/crewai-edit")`.
Offline traces contain workflow text and task metadata. Keep real inputs private.

## Compare revisions and verify returned data

```python
from copy import deepcopy
from pathlib import Path
from infini.crewai_adapter import CrewAIAdapter

adapter = CrewAIAdapter()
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
`.infini-memory/crewai/` by workflow name and version. Offline tasks
receive the most recent summaries. Zero disables recall. An explicit
`memory.persist: false` overrides `LESSONS.append`. Only list artifact names
under `memory.artifacts` if their values may be stored locally. CrewAI saves input digests only.
To read selected values use `AdapterMemory(loop, output_dir, adapter.name).artifacts()`
from `infini.adapter_memory`.

## Get help

Check the installed runtime and Python version, then run the example in a
fresh directory. Include the failing command, exit code, expected behavior
and a small synthetic Loopfile in [the review](https://github.com/NickAltstein/infini/pull/36)
or [a bug report](https://github.com/NickAltstein/infini/issues/new/choose).
Remove credentials, real data and private paths. For a wrong engine, include
only the `engine` object from the trace. For a replay issue, include the step
ID and whether the original run was offline.
