"""Semantic Loopfile comparison for execution adapters (SDK DIFF)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .parse import Loopfile, to_dict


@dataclass(frozen=True)
class Diff:
    classification: str
    changes: tuple[str, ...]

    def to_markdown(self) -> str:
        # Keep prompts, commands, tool configuration and credentials out of reports.
        rows = "\n".join(f"- {item}" for item in self.changes)
        return f"### Loopfile diff ({self.classification})\n\n{rows or 'No semantic changes.'}"


def _sections(loop: Loopfile) -> dict:
    data = to_dict(loop)
    # The parser retains these optional schema fields only in the source mapping.
    for section, key, extra in (("AGENTS", "name", "prompt"), ("STEPS", "id", "command")):
        raw = {item[key]: item for item in loop.raw.get(section, [])}
        indexed = {}
        for item in data[section]:
            name = item[key]
            if name in indexed:
                raise ValueError(f"Duplicate {section} {key}: {name}")
            indexed[name] = {**item, extra: raw.get(name, {}).get(extra)}
        data[section] = indexed
    data["memory"] = loop.raw.get("memory")
    return data


def diff(v1: Loopfile, v2: Loopfile) -> Diff:
    """Compare by identity. Removals and changed execution contracts outrank additions."""
    old, new = _sections(v1), _sections(v2)
    rows = []
    levels = ("additive", "compatible", "breaking")
    severity = 0

    def change(path, detail, level):
        nonlocal severity
        severity = max(severity, level)
        rows.append(f"`{path}` {detail}")

    for section in ("AGENTS", "STEPS"):
        left, right = old[section], new[section]
        for name in sorted(left.keys() | right.keys()):
            path = f"{section}.{name}"
            if name not in left:
                change(path, "added", 0)
            elif name not in right:
                change(path, "removed", 2)
            else:
                for key, value in left[name].items():
                    if value != right[name][key]:
                        change(f"{path}.{key}", "changed", 2)
        # Reordering steps can affect execution even with identical dependencies.
        if section == "STEPS" and [k for k in left if k in right] != [k for k in right if k in left]:
            change(section, "execution order changed", 2)

    for section in ("VERIFY", "BUDGET"):
        for key, before in old[section].items():
            after = new[section][key]
            if before == after:
                continue
            path = f"{section}.{key}"
            if isinstance(before, list):
                previous, current = Counter(before), Counter(after)
                if previous - current:
                    change(path, "checks removed or replaced", 2)
                elif current - previous:
                    change(path, "checks added", 0)
            elif key in ("dollars", "minutes", "tokens", "confidence_threshold"):
                change(path, f"{before} → {after}", 1)
            else:
                change(path, "changed", 2)

    for key in ("LOOPFILE", "OBJECTIVE", "STOP_WHEN", "LESSONS", "STATE", "ENGINE", "TOOLS", "memory"):
        if old[key] != new[key]:
            change(key, "changed", 2)
    return Diff(levels[severity] if rows else "compatible", tuple(rows))
