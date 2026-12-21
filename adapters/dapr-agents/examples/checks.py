"""Run a local translation or latency release check through Dapr Agents."""

import argparse
import json
import sys
from pathlib import Path


def catalog(path):
    def unique(pairs):
        messages = dict(pairs)
        if len(messages) != len(pairs):
            raise ValueError(f"{path}: duplicate message key")
        return messages

    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    if not isinstance(data, dict) or any(
        not key.strip() or not isinstance(text, str) for key, text in data.items()
    ):
        raise ValueError(
            f"{path}: expected a flat object with message keys and string values"
        )
    return data


def translation_tools(args):
    def source_keys(inputs: dict) -> dict:
        """Extract the required keys from the source language."""
        keys = sorted(catalog(args.source))
        if not keys:
            raise ValueError("Empty source catalog")
        return {"keys.json": json.dumps(keys)}

    def translated_strings(inputs: dict) -> dict:
        """Load the translated messages."""
        return {"messages.json": json.dumps(catalog(args.target))}

    def compare_keys(inputs: dict) -> dict:
        """Report key differences without printing message contents."""
        required = set(json.loads(inputs["source"]["keys.json"]))
        target = json.loads(inputs["target"]["messages.json"])
        issues = {
            "missing": sorted(required - target.keys()),
            "extra": sorted(target.keys() - required),
            "blank": sorted(
                k for k in required & target.keys() if not target[k].strip()
            ),
        }
        return {
            "report.json": json.dumps({"passed": not any(issues.values()), **issues})
        }

    return source_keys, translated_strings, compare_keys


def latency_tools(args):
    def latency_percentile(inputs: dict) -> dict:
        """Compute the 95th percentile without interpolation."""
        values = json.loads(args.samples.read_text(encoding="utf-8-sig"))
        if (
            not isinstance(values, list)
            or not values
            or any(type(v) is not int or v < 0 for v in values)
        ):
            raise ValueError(
                "Expected a nonempty array of nonnegative integer milliseconds"
            )
        # Nearest rank is ceil(0.95 * n), one-based.
        index = (95 * len(values) - 1) // 100
        return {
            "p95.json": json.dumps(
                {"count": len(values), "p95_ms": sorted(values)[index]}
            )
        }

    def check_limit(inputs: dict) -> dict:
        """Accept p95 at or below the selected limit."""
        stats = json.loads(inputs["samples"]["p95.json"])
        stats.update(limit_ms=args.limit_ms, passed=stats["p95_ms"] <= args.limit_ms)
        return {"report.json": json.dumps(stats)}

    return latency_percentile, check_limit


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, help="Trace directory (default runs/<check>)"
    )
    checks = parser.add_subparsers(dest="check", required=True)
    translations = checks.add_parser("translations")
    translations.add_argument("source", type=Path)
    translations.add_argument("target", type=Path)
    latency = checks.add_parser("latency")
    latency.add_argument("samples", type=Path)
    latency.add_argument("--limit-ms", type=int, required=True)
    args = parser.parse_args(argv)
    if args.check == "latency" and args.limit_ms < 0:
        parser.error("--limit-ms must be nonnegative")

    try:
        from dapr_agents.tool import AgentTool
        from dapr_agents.tool.executor import AgentToolExecutor
        from infini.dapr_adapter import DaprAgentsAdapter
        from infini.parse import ParseError, parse_file
    except ImportError as exc:
        print(
            f"{exc}. Install with python -m pip install -e '.[dapr-agents]'",
            file=sys.stderr,
        )
        return 2

    try:
        loop = parse_file(Path(__file__).with_name(f"{args.check}-loop.yaml"))
        funcs = (
            latency_tools(args) if args.check == "latency" else translation_tools(args)
        )
        executor = AgentToolExecutor(tools=[AgentTool.from_func(f) for f in funcs])
        adapter = DaprAgentsAdapter(executor)
        output = args.output or Path("runs") / args.check
        trace = adapter.run(loop, mock=False, output_dir=output, verbose=False)
        if trace.outcome != "verified":
            raise RuntimeError(f"Workflow ended with {trace.outcome}")
        report = adapter.outputs["report"]["report.json"]
        passed = json.loads(report)["passed"]
    except (OSError, ParseError, RuntimeError, ValueError, KeyError) as exc:
        print(f"{args.check} check failed: {exc}", file=sys.stderr)
        return 2
    print(report)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
