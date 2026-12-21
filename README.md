# INFINI

A local-first loop runner: a `Loopfile` with budget limits, a stagnation stop (`stagnation_limit = 2`), and JSON traces (`run.json`) you can inspect, replay, diff, and sign.

**Status: alpha**

[![INFINI CI](https://github.com/NickAltstein/infini/actions/workflows/infini-ci.yml/badge.svg)](https://github.com/NickAltstein/infini/actions/workflows/infini-ci.yml)

The package is `infini-cli`. The published PyPI release is `1.1.0`; newer work on `main` (version `1.2.0` in `pyproject.toml`) is unreleased. The `infini` name on PyPI belongs to a different project.

---

## 60-second `uv` Quickstart

Run in a fresh virtual environment from a source checkout (Python 3.11–3.13):

```bash
git clone https://github.com/NickAltstein/infini.git
cd infini
uv venv --python 3.13 && source .venv/bin/activate
uv pip install -e ".[dev]"
cp examples/quickstart.yaml loop.yaml
```

```bash
infini validate loop.yaml                 # check the Loopfile against the schema
infini run loop.yaml --mock               # run with the mock engine; writes runs/latest/run.json
infini inspect runs/latest/               # steps, verification results, and lessons
infini replay runs/latest/ --step s1      # re-run from step s1; writes runs/replay-s1/run.json
infini diff runs/latest/run.json runs/replay-s1/run.json
```

Real output from running those commands in a clean directory:

```text
$ infini validate loop.yaml
✓ valid  quickstart@1.0.0  (LOOPFILE-1.0)
  objective: Generate project summary report and verify delivery.
  agents: 1  steps: 1  verify: 1 syntactic + 1 semantic
  budget: $1 / 5m

$ infini run loop.yaml --mock
▶ engine: infini-reference (mock)
▶ reading state... none found, starting fresh
▶ objective: Generate project summary report and verify delivery.
▶ budget: $1 / 5m (payment: api_key, settlement: hold_until_verified)
▶ iteration 1
  ✓ s1 analyze  $0.01 · 0.6m
▶ verification:
  ✓ report.md:exists
  ✗ judge:summary_quality>=80 (conf 78.0)
  ✗ mean confidence 78.0 < threshold 80
▶ iteration 2
  ✓ s1 analyze  $0.01 · 0.7m
▶ verification:
  ✓ report.md:exists
  ✓ judge:summary_quality>=80 (conf 82.0)
✓ shipped. state saved. lessons appended.
▶ cost: $0.02 / $1 · 1.2m / 5m
▶ outcome: verified (settlement: settled)
▶ trace: runs/latest/run.json
```

> `"verified"` above is INFINI's internal outcome label, not an independent check. `--step` takes a step ID that exists in the trace (`quickstart.yaml` has `s1`).

Terminal recording: [assets/demo.cast](assets/demo.cast) (asciicast v2 capture of the quickstart).

### Sign and verify a trace offline

```bash
infini run loop.yaml --mock --sign -o runs/signed
infini verify-trace runs/signed/run.json
```

`verify-trace` checks the Ed25519 signature against the public key embedded in the trace, or against `--key` if you pass one. Only `--key` ties the trace to a key you already trust.

### What mock mode does and does not do

`--mock` is the default and needs no API key. It simulates step results, costs, and times; the dollar and minute figures in its output are not real spend. Mock file checks such as `report.md:exists` pass whether or not the file exists, and mock runs do not write the declared artifacts. Use `--live` (with the `live` extra and an Anthropic or OpenAI key) to call a real model.

---

## OpenTelemetry-style trace export (experimental GenAI attributes)

Pass `--otel` to `infini run` (or run `infini export-otel <run.json>`) to write `otel-trace.json` alongside `run.json`:

```bash
infini run loop.yaml --mock --otel -o runs/otel
```

`runs/otel/otel-trace.json` is an OTel `resourceSpans` JSON document (7 spans for the quickstart run) with experimental `gen_ai.*` attributes (`gen_ai.system`, `gen_ai.workflow.name`, `gen_ai.workflow.outcome`, `gen_ai.workflow.iterations`, `engine.type`, `cost.dollars`, `cost.minutes`).

---

## What works / what's mock or simulated / what's not built

This summary matches [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md):

- **Works (tested):** Loopfile parser and JSON Schema validation (`LOOPFILE-1.0`), reference mock engine with budget caps (`dollars`, `minutes`, `tokens`), `STOP_WHEN` and `stagnation_limit = 2`, JSON `run.json` traces, deterministic replay and step divergence diffing, Ed25519 trace signing (`--sign`) and offline `verify-trace`, experimental OpenTelemetry-style export (`--otel` / `export-otel`), local SQLite task bus (`~/.infini/infini.db`) with atomic `ack_task` claiming (`WHERE status='pending'`), and the stdio MCP client (`cli/tests/test_mcp_runtime.py`).
- **Hook present:** Pre-action governance seam (`governance.py`); the Birkin integration test is skipped when Birkin is not installed.
- **[Dapr Agents](adapters/dapr-agents/):** check a local tool registry before execution, compare order and delivery CSVs with registered Python tools, or run the offline suite with the optional `dapr-agents` extra.
- **Mock only or simulated:** `--plan` runs a sequential simulated Planner/Worker/Inspector demo (`outcome: "simulated"`) and does not execute steps through a live runtime. LangGraph, Hermes, OpenClaw, and Local adapters are mock-only. The optional [CrewAI adapter](adapters/crewai/) runs a native sequential crew with a deterministic offline model.
- **Not built:** Live execution for CrewAI, AutoGen, or Mastra (CLI fails closed), distributed multi-node scheduling, and packaged UI startup from `pip install infini-cli` (`observatory-ui/` is a separate Next.js app).

---

## Trace format (`run.json`)

Traces are JSON files (`run.json`), documented in [docs/trace-schema.md](docs/trace-schema.md). SQLite (`~/.infini/infini.db`) is **only** used for the local task/message/lesson coordination bus (`infini task`, `infini skill`, and `--plan`), never for storing run traces.

---

## Limits

- `task_manager.ack_task` uses a conditional SQLite `UPDATE ... WHERE id = ? AND status = 'pending'` tested under two concurrent threads in `cli/tests/test_task_manager_race.py`. Multi-process/multi-node scaling and concurrent multi-agent execution are not tested or claimed.
- Interrupted runs may not resume.
- The mock engine is for exercising the CLI offline; its costs, times, and file checks are simulated.

---

## Repository layout

```text
infini/
├── cli/src/infini/   # CLI and reference engine
├── cli/tests/        # pytest suite (unit, race, schema, OTel, loop brakes)
├── docs/             # trace schema, ADRs, archived launch drafts
├── examples/         # example Loopfiles (including quickstart.yaml)
├── spec/             # Loopfile specification, RFCs, and schema
└── tests/            # conformance cases and corpus
```

## License

MIT © [Nick Altstein](https://github.com/NickAltstein)
