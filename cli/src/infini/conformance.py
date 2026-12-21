"""Execute fixtures and compare their traces to expected.json."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from .engine_dispatch import run_engine
from .parse import ParseError, parse_file
from .trace import Trace

console = Console()


@dataclass
class ConformanceResult:
    test_name: str
    status: str  # pass | fail | skip
    detail: str
    required_capabilities: list[str]


def _failures(trace: Trace, expected: dict) -> list[str]:
    failures = []
    outcome = expected.get("expected_outcome", "verified")
    if trace.outcome != outcome:
        failures.append(f"outcome: got {trace.outcome}, expected {outcome}")
    steps = expected.get("expected_steps")
    if steps is not None and len(trace.steps) != steps:
        failures.append(f"steps: got {len(trace.steps)}, expected {steps}")
    minimum = expected.get("min_iterations", 0)
    maximum = expected.get("max_iterations", 5)
    if not minimum <= trace.iterations <= maximum:
        failures.append(f"iterations: got {trace.iterations}, expected {minimum} to {maximum}")
    counts = expected.get("expected_verifications", {})
    syntactic = sum(v.confidence is None for v in trace.verifications)
    semantic = len(trace.verifications) - syntactic
    for key, actual in (("syntactic_count", syntactic), ("semantic_count", semantic)):
        if key in counts and counts[key] != actual:
            failures.append(f"{key}: got {actual}, expected {counts[key]}")
    for unit, limit in expected.get("budget", {}).items():
        spent = trace.budget.get(f"spent_{unit}")
        if limit is not None and (spent is None or spent > limit):
            failures.append(f"budget {unit}: got {spent}, max {limit}")
    return failures


def evaluate_case(
    test_dir: Path,
    run_dir: Path,
    engine: str,
    mock: bool,
    supported: list[str] | None = None,
) -> ConformanceResult:
    """Use exactly the same runner and assertions in conformance and certify."""
    name = test_dir.name
    path = test_dir / "expected.json"
    try:
        expected = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(expected, dict):
            raise TypeError("expected an object")
        required = expected.get("required_capabilities", [])
        if not isinstance(required, list) or not all(isinstance(cap, str) for cap in required):
            raise ValueError("required_capabilities must be a list of strings")
    except (OSError, TypeError, ValueError) as e:
        return ConformanceResult(name, "fail", f"expected.json invalid: {e}", [])

    if supported is not None:
        missing = [cap for cap in required if cap not in supported]
        if missing:
            return ConformanceResult(name, "skip", f"missing capabilities: {', '.join(missing)}", required)

    try:
        lf = parse_file(test_dir / "Loopfile.yaml")
        trace = run_engine(engine, lf, output_dir=run_dir, mock=mock, deterministic=True)
        failures = _failures(trace, expected)
    except ParseError as e:
        return ConformanceResult(name, "fail", f"parse error: {e}", required)
    except Exception as e:
        return ConformanceResult(name, "fail", f"run error: {e}", required)

    if failures:
        return ConformanceResult(name, "fail", "; ".join(failures), required)
    detail = f"outcome={trace.outcome}, steps={len(trace.steps)}, iters={trace.iterations}"
    return ConformanceResult(name, "pass", detail, required)


def run_conformance(
    conformance_dir: str | Path,
    engine: str = "infini",
    mock: bool = True,
    verbose: bool = True,
) -> int:
    """Return 0 for an all-pass suite, 1 for failures or 2 for missing tests."""
    conformance_dir = Path(conformance_dir)
    if not conformance_dir.is_dir():
        console.print(f"[red]Conformance directory not found: {conformance_dir}[/red]")
        return 2

    test_dirs = sorted(d for d in conformance_dir.iterdir() if (d / "Loopfile.yaml").is_file())
    if not test_dirs:
        console.print(f"[yellow]No conformance tests found in {conformance_dir}[/yellow]")
        return 2

    console.rule(f"[bold]INFINI Conformance Suite — {len(test_dirs)} tests[/bold]")
    console.print(f"[dim]  engine: {escape(engine)}  ·  mock: {mock}[/dim]\n")

    table = Table(title="Conformance Results", show_lines=False)
    table.add_column("Test", style="bold")
    table.add_column("Result")
    table.add_column("Detail", style="dim")
    passed = 0
    for test_dir in test_dirs:
        result = evaluate_case(test_dir, Path("runs/conformance") / test_dir.name, engine, mock)
        ok = result.status == "pass"
        passed += int(ok)
        if verbose:
            icon = "[green]✓[/green]" if ok else "[red]✗[/red]"
            console.print(f"  {icon} {escape(result.test_name)} — {escape(result.detail)}")
        result_str = "[green]PASS[/green]" if ok else "[red]FAIL[/red]"
        table.add_row(escape(result.test_name), result_str, escape(result.detail))
    console.print(table)

    failed = len(test_dirs) - passed
    console.print(f"\n[bold]{passed} passed, {failed} failed[/bold]")
    return 0 if failed == 0 else 1
