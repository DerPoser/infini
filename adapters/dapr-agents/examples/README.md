# Run local Dapr Agents checks

From the repository root, install the adapter once.

```sh
python -m pip install -e '.[dapr-agents]'
```

All three workflows run registered Python tools without a sidecar or model
provider. Each prints a JSON report on success (exit 0) or when it finds
a discrepancy (exit 1). Invalid inputs or failed execution return exit 2.
Use a fresh trace directory per job. A verified trace means the tools
finished and returned the expected artifacts. Use the exit code to decide
whether to proceed.

## Check a delivery against an order

Use one order and the deliveries for that order. Both files must be UTF-8 CSV
with the exact header `sku,quantity`. SKUs are case-sensitive after trimming
spaces. Quantities are positive whole units. Each row contributes to the sum,
so include each delivery line once. A header-only delivery file means nothing
has arrived.

With the Dapr Agents extra installed, run from the repository root.

```sh
example=adapters/dapr-agents/examples
python "$example/receiving.py" "$example/orders.csv" "$example/deliveries.csv"
```

The sample has ten ordered and ten received units. Five brushes arrived in two
shipments. The missing roller and extra tray cancel out in the total but appear
separately in the JSON report on stdout. A negative delta means a shortage.
A SKU on just one side has zero units on the other.

| Exit | Meaning |
| --- | --- |
| 0 | All SKUs match |
| 1 | At least one difference, as in the sample |
| 2 | Invalid input, missing dependencies or workflow failure |

Use the exit code before reading stdout. Codes 0 and 1 return a single JSON
report. Code 2 leaves stdout empty and sends diagnostics to stderr. Do not
treat a setup failure as a stock discrepancy. A failure before execution
does not create a trace, so use a fresh output directory for each check.

The script registers three local Python tools. It reads both CSVs and compares
the in-memory JSON returned by the two readers. The trace goes to
`runs/receiving/run.json` by default. Choose a separate directory with
`--output` to keep previous traces. A verified run means the comparison
succeeded even when it found differences. Running the Loopfile separately
with `--mock` exercises the workflow without reading either CSV.

## Check translated messages

[translations-loop.yaml](translations-loop.yaml) joins two independent
readers. Supply flat UTF-8 JSON objects with unique, nonblank message keys
and string values. The source must have at least one key. An empty target
means every translation is missing.

```sh
example=adapters/dapr-agents/examples
python "$example/checks.py" translations "$example/en.json" "$example/de.json"
```

The sample exits 1. The target lacks `retry`, adds `cancel` and leaves
`close` blank. Only keys appear in the report. The check cannot judge
the quality of translated text.

## Check a release latency limit

[latency-loop.yaml](latency-loop.yaml) reads a nonempty JSON array of
nonnegative whole milliseconds. Use one sample per request. The first
tool finds the nearest-rank 95th percentile, at position
`ceil(0.95 * count)` in the sorted samples, starting from 1. The second
tool checks it against an inclusive threshold.

```sh
example=adapters/dapr-agents/examples
python "$example/checks.py" latency "$example/latency-ms.json" --limit-ms 250
```

Among these 20 measurements, the 19th is 250 ms and the slowest is 350 ms.
The sample passes at 250 ms and fails at 249 ms. The caller chooses the
threshold and sample size.

Both `checks.py` commands write `runs/<check>/run.json`. To override this,
put `--output DIR` before `translations` or `latency`.
