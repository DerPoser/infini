# INFINI — Implementation Status (December 2026)

This document catalogs the current implementation status, test coverage, and unbuilt or simulated parts of `infini-cli` (`1.2.0` in repo; `Status: alpha`).

---

## 1. Engine & Runtime Status

| Component | Status | Capability & Notes | Tests / Evidence |
| :--- | :---: | :--- | :--- |
| **Loopfile Parser & Schema** | **Works (tested)** | JSON Schema validation (`LOOPFILE-1.0`), DAG topological sorting, YAML parsing | `test_parse.py`, `schema.json` |
| **Reference Engine (Mock)** | **Works (tested)** | Budget caps (`dollars`, `minutes`, `tokens`), `STOP_WHEN`, `stagnation_limit = 2`, JSON `run.json` traces | `test_mock.py`, `test_loop_brakes.py`, `test_runtime_resilience.py` |
| **Deterministic Replay & Diff** | **Works (tested)** | Step-level replay from `run.json` and first-step divergence diffing | `diff.py`, `test_otel_portability.py` |
| **Trace Signing & Verification** | **Works (tested)** | Pure-Python Ed25519 signing (`--sign`) and offline verification (`verify-trace`) | `crypto.py`, `test_signing.py` |
| **Task Bus (`task_manager` / SQLite)** | **Works (tested)** | Local SQLite task/message/lesson tables at `~/.infini/infini.db`; atomic `ack_task` claim (`WHERE status='pending'`) | `db.py`, `task_manager.py`, `test_task_manager_race.py` |
| **OpenTelemetry-Style Export** | **Works (tested)** | Experimental `gen_ai.*` attribute JSON export (`--otel` / `export-otel`) | `otel.py`, `test_otel_portability.py` |
| **MCP Stdio Client** | **Works (tested)** | In-process & subprocess MCP stdio client with namespaced tools | `mcp_client.py`, `mcp_runtime.py`, `test_mcp_runtime.py` |
| **Pre-Action Governance Hook** | **Works (hook present)** | Hook present; integration test skipped when Birkin isn't installed | `governance.py`, `test_birkin_integration.py` |
| **3-Agent Orchestrator (`--plan`)** | **Simulated** | Sequential in-process demo returning template step strings and simulated verdict (`outcome: "simulated"`) | `orchestrator.py` |
| **Dapr Agents** | **Local tools and offline CLI** | Exact registry preflight and local AgentTool execution in Python. CLI uses isolated receipt tools. No sidecar or durable workflows. | `adapters/dapr-agents/`, `test_dapr_adapter.py`, `test_dapr_dispatch.py`, `test_dapr_example.py` |
| **LangGraph Adapter** | **Mock only** | Loopfile to StateGraph translation & mock trace simulation | `adapters/langgraph/`, `test_langgraph_adapter.py` |
| **Hermes / OpenClaw / Local** | **Mock only** | Manifest compatibility and simulated trace generation | `adapters/`, `test_certify.py` |
| **CrewAI** | **Offline only** | Native sequential crew, deterministic local model, declared artifact and simulated content checks | [Adapter](adapters/crewai/), `test_crewai_adapter.py` |
| **AutoGen / Mastra / Live Multi-Agent** | **Not built** | Manifest stubs or unimplemented live runtime execution; CLI fails closed | `adapters/` |

---

## 2. Test & Check Baselines

- **Unit & Integration Suite (`pytest cli/tests -q`):** `70 passed, 1 skipped` on Python 3.13.18. The 1 skipped test is `test_birkin_integration.py` when Birkin is not installed.
- **Conformance Suite (`infini conformance tests/conformance/ --engine infini --mock`):** 9/9 passing (`browser-loop`, `cost-loop`, `mcp-loop`, `memory-loop`, `parallel-loop`, `research-loop`, `retry-loop`, `simple-loop`, `verification-loop`).
- **Mock-Engine Benchmark (`benchmarks/results.json`):** 100.0% replay determinism across 100 mock runs and 1.846 ms mean per-step overhead — mock-engine numbers recorded 2026-11-05 on Python 3.11.16 / Apple M4.

---

## 3. Deferred Items

1. **Live Concurrent Multi-Agent Execution:** `--plan` is a sequential simulated demo, and SQLite is a local coordination bus rather than a distributed scheduler.
2. **Live External Framework Adapters:** LangGraph, Hermes, OpenClaw, CrewAI, AutoGen, and Mastra remain mock-only or stubs to keep the core CLI zero-config offline.
3. **Observatory UI Packaging:** `observatory-ui/` is a separate Next.js app in the repo and does not start from a plain `pip install infini-cli`.
