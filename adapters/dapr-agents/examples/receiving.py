"""Reconcile one order against all its deliveries using local Dapr Agents tools."""

import argparse
import csv
import json
import sys
from pathlib import Path


def totals(path: Path, *, allow_empty: bool = False) -> dict[str, int]:
    counts = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source, strict=True)
        if next(reader, None) != ["sku", "quantity"]:
            raise ValueError(f"{path}: expected sku,quantity header")
        for row in reader:
            if len(row) != 2 or not row[0].strip():
                raise ValueError(f"{path}:{reader.line_num}: expected SKU and quantity")
            sku, units = (field.strip() for field in row)
            if not units.isascii() or not units.isdecimal() or int(units) < 1:
                raise ValueError(
                    f"{path}:{reader.line_num}: expected a positive integer"
                )
            counts[sku] = counts.get(sku, 0) + int(units)
    if not counts and not allow_empty:
        raise ValueError(f"{path}: empty order")
    return counts


def compare_totals(inputs: dict) -> dict:
    """Match the two upstream artifacts by SKU, never by row position or total units."""
    orders = json.loads(inputs["orders"]["orders.json"])
    deliveries = json.loads(inputs["deliveries"]["deliveries.json"])
    differences = []
    items = sorted(orders.keys() | deliveries.keys())
    for sku in items:
        ordered, received = orders.get(sku, 0), deliveries.get(sku, 0)
        if ordered != received:
            differences.append(
                {
                    "sku": sku,
                    "ordered": ordered,
                    "received": received,
                    "delta": received - ordered,
                }
            )
    report = {"checked": len(items), "differences": differences}
    return {"report.json": json.dumps(report)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("orders", type=Path)
    parser.add_argument("deliveries", type=Path)
    parser.add_argument("--output", type=Path, default=Path("runs/receiving"))
    args = parser.parse_args(argv)

    try:
        from dapr_agents.tool import AgentTool
        from dapr_agents.tool.executor import AgentToolExecutor
        from infini.dapr_adapter import DaprAgentsAdapter
        from infini.parse import ParseError
    except ImportError as exc:
        print(
            f"Receiving check failed: {exc}. "
            "From the repository root, run python -m pip install -e '.[dapr-agents]'.",
            file=sys.stderr,
        )
        return 2

    def read_orders(inputs: dict) -> dict:
        """Read the selected order file."""
        return {"orders.json": json.dumps(totals(args.orders))}

    def read_deliveries(inputs: dict) -> dict:
        """Read all deliveries for the order, possibly none."""
        return {
            "deliveries.json": json.dumps(totals(args.deliveries, allow_empty=True))
        }

    try:
        tasks = (read_orders, read_deliveries, compare_totals)
        executor = AgentToolExecutor(tools=[AgentTool.from_func(f) for f in tasks])
        adapter = DaprAgentsAdapter(executor)
        loop = adapter.parse(
            Path(__file__).with_name("Loopfile.yaml").read_text(encoding="utf-8")
        )
        trace = adapter.run(loop, mock=False, output_dir=args.output, verbose=False)
        if trace.outcome != "verified":
            raise RuntimeError(f"Workflow ended with {trace.outcome}")
        report = adapter.outputs.get("reconcile", {}).get("report.json")
        if not report:
            raise RuntimeError("The reconcile step did not produce report.json")
        differences = json.loads(report)["differences"]
    except (OSError, ParseError, RuntimeError, ValueError, csv.Error) as exc:
        print(f"Receiving check failed: {exc}", file=sys.stderr)
        return 2
    print(report)
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main())
