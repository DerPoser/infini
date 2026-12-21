# Check a delivery against an order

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
