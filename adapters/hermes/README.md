# Run text steps with Hermes

Use `--engine hermes --live` to send a Loopfile to the installed Nous Research
Hermes Agent SDK, one text turn per step. This works with a local model and
does not require a separate Hermes gateway. The CLI defaults to offline simulation.
An ENGINE block alone never opts a run into inference.

## Try it offline

From the repository root, with the core CLI installed, run

```sh
infini run adapters/hermes/examples/local-brief.yaml --engine hermes --mock -o runs/brief-mock
infini inspect runs/brief-mock
```

The mock trace identifies the reference simulator in
`extensions.hermes.executor`. Its costs and artifacts are simulated.

## Run with a local model

Use a virtual environment and an unmetered, keyless local server implementing
OpenAI-compatible streaming Chat Completions. The example uses port 8080 and
the model name `qwen2.5-0.5b-instruct`. Set both variables to match your server.

```sh
python -m pip install -e '.[hermes]'
export INFINI_HERMES_BASE_URL=http://127.0.0.1:8080/v1
export INFINI_HERMES_MODEL=qwen2.5-0.5b-instruct
infini run adapters/hermes/examples/local-brief.yaml --engine hermes --live -o runs/brief
infini inspect runs/brief
```

The first turn drafts a library notice. The second receives the draft through
`depends_on` and writes the final response to a fresh subdirectory of
`runs/brief`. Read the relative path in `steps[1].artifacts[0]` and the response
in `steps[1].extensions.hermes.output` in `run.json`. Treat the trace as private
when responses contain sensitive material.

The endpoint must use HTTP on 127.0.0.1 or [::1] with an explicit port.
Use a trusted local server. A loopback address cannot guarantee that the server
itself does not forward data. Each turn runs in a separate Python process with
a fresh Hermes home, no inherited provider keys, no context files, memory or
tools. The configured model applies to all agents. The adapter passes the
objective, agent role and prompt, step action and direct dependency responses
as JSON via stdin. The SDK can query the server for model metadata.

## Supported live runs

- Steps execute in dependency order. A step may declare one relative UTF-8
  text output. Each iteration has its own output directory.
- Supported checks are `schema:valid`, `steps:all_executed`, and `exists`,
  `non_empty`, `valid_json` or `contains:TEXT` on declared outputs.
- The process timeout uses the remaining minute budget. Token and estimated
  dollar caps are checked after each call, so the final call can overshoot.
  A local model with no known price records zero and a cost status of
  `unknown`. This is not a billing receipt. STOP_WHEN supports
  `all_verify_passed` and limits on iterations, tokens, cost or dollars.
- A failed, incomplete, empty or timed-out response stops the run with a
  nonzero exit. Inspect `extensions.hermes.error`. There is no live fallback.
- Tools, commands, semantic judges, automatic retries, persistent state,
  governance settings and wallet payments are outside this text runner.
  The older governance examples remain offline examples. The legacy
  `HermesVerifyAdapter` is separate from step execution.

## Check the adapter

```sh
python -m pytest -q cli/tests/test_hermes.py
infini conformance tests/conformance --engine hermes --mock
infini certify adapters/hermes --engine hermes --mock -o runs/hermes-report
```

Both corpus commands exercise the offline adapter. To exercise installed Hermes
with the local server above and the same environment variables, run

```sh
INFINI_TEST_HERMES=1 python -m pytest -q cli/tests/test_hermes.py -k installed_hermes
```
