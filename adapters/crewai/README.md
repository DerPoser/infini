# Run Loopfiles on CrewAI offline

Use this adapter to check how a Loopfile routes work between agents before
connecting a model provider. A native CrewAI crew runs each iteration. A
local `BaseLLM` returns a digest of its actual input, including upstream
task outputs. A change to one branch should affect that branch and its
consumers while leaving independent tasks unchanged.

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
  export. Native parallel execution, live providers, step retries, persistent
  memory and checkpoint replay are outside this adapter. The CLI rejects
  `--live`, `--plan`, `--work-dir` and CrewAI replay.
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
