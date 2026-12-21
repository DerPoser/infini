"""Loopfile engines shared by run, conformance and certification."""
from __future__ import annotations

from pathlib import Path

from . import engine as reference
from .parse import Loopfile
from .trace import Trace


def run_engine(
    engine: str,
    loopfile: Loopfile,
    *,
    output_dir: str | Path,
    mock: bool,
    max_iterations: int = 5,
    verbose: bool = False,
    deterministic: bool = False,
    working_dir: str | Path | None = None,
) -> Trace:
    """Never substitute the reference runner for an unavailable engine."""
    if not mock:
        raise RuntimeError(f"Engine '{engine}' requires --mock here. Live execution is unsupported.")

    if engine in ("infini", "reference"):
        trace = reference.run(
            loopfile, mock=True, output_dir=output_dir, max_iterations=max_iterations,
            verbose=verbose, deterministic=deterministic, working_dir=working_dir,
        )
        expected_type = "infini-reference"
    elif engine == "crewai":
        if working_dir is not None:
            raise RuntimeError("CrewAI offline runs do not support --work-dir.")
        from .crewai_adapter import CrewAIAdapter

        trace = CrewAIAdapter().run(
            loopfile, mock=True, output_dir=output_dir, max_iterations=max_iterations,
            verbose=verbose,
        )
        expected_type = engine
    elif engine == "dapr-agents":
        if working_dir is not None:
            raise RuntimeError("Dapr Agents offline runs do not support --work-dir.")
        from .dapr_adapter import DaprAgentsAdapter

        trace = DaprAgentsAdapter().run(
            loopfile, mock=True, output_dir=output_dir, max_iterations=max_iterations,
            verbose=verbose,
        )
        expected_type = engine
    else:
        raise RuntimeError(f"Unsupported engine '{engine}'. Choose infini, reference, dapr-agents or crewai.")

    actual_type = trace.engine.get("type")
    if actual_type != expected_type:
        raise RuntimeError(f"Expected engine '{expected_type}', got '{actual_type}' in the trace.")
    return trace
