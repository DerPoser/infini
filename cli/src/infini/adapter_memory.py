"""Opt-in local memory shared by offline adapters.

Within an output directory, one JSON line per verified run is appended to
the loop's LESSONS.path, scoped by runtime, loop name and version. Only
explicitly selected returned artifacts are persisted, never arbitrary files.
"""
from __future__ import annotations

import json
from collections import deque
from pathlib import Path

from .parse import Loopfile
from .trace import Trace


class AdapterMemory:
    def __init__(self, loopfile: Loopfile, output_dir: str | Path, engine: str):
        config = loopfile.raw.get("memory", {})
        lessons = loopfile.lessons or {}
        self.enabled = config.get("persist", lessons.get("append", False))
        self.window = config.get("context_window", 5)
        self.selected = set(config.get("artifacts", ()))
        self.loop = loopfile
        self.engine = engine
        if not self.enabled:
            return

        root = Path(output_dir).resolve()
        name = f"{loopfile.name}@{loopfile.version}"
        scope = root / ".infini-memory" / engine / name
        self.path = scope / lessons.get("path", "lessons.jsonl")
        if (
            not self.path.is_relative_to(scope)
            or not scope.is_relative_to(root)
            or self.path == scope
            or self.path.resolve() != self.path
        ):
            raise ValueError("LESSONS.path must stay inside the loop's memory directory")

    def _recent(self, count):
        if not self.enabled or not count or not self.path.exists():
            return []
        with self.path.open(encoding="utf-8") as source:
            return [json.loads(line) for line in deque(source, maxlen=count)]

    def recall(self) -> list[str]:
        """Return at most context_window prior summaries, oldest first."""
        return [entry["lesson"] for entry in self._recent(self.window)]

    def artifacts(self) -> dict[str, dict[str, str]]:
        """Return only the current allowlist from the last successful run."""
        recent = self._recent(1)
        if not recent:
            return {}
        return self._select(recent[0]["artifacts"])

    def _select(self, outputs):
        selected = {}
        for step in self.loop.steps:
            values = outputs.get(step.id, {})
            keys = self.selected.intersection(step.produces, values)
            if keys:
                selected[step.id] = {key: values[key] for key in sorted(keys)}
        return selected

    def remember(self, trace: Trace, outputs: dict[str, dict[str, str]] | None = None) -> None:
        """Save run facts only, plus selected tool outputs when explicitly supplied."""
        if not self.enabled or trace.outcome != "verified":
            return
        if trace.loopfile != self.loop.name or trace.engine["type"] != self.engine:
            raise ValueError("Memory and trace must belong to the same loop and engine")
        lesson = (
            f"{trace.loopfile} verified after {trace.iterations} iteration(s), "
            f"{len(trace.steps)} step(s), {len(trace.verifications)} check(s)."
        )
        record = {"lesson": lesson, "artifacts": self._select(outputs or {})}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as destination:
            destination.write(json.dumps(record, sort_keys=True) + "\n")
        trace.lessons.append(lesson)
