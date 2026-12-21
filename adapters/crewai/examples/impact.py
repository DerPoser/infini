"""Check which CrewAI tasks receive different inputs across two Loopfiles."""

import argparse
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from infini.crewai_adapter import CrewAIAdapter
from infini.parse import ParseError, parse_file


def receipts(loop, directory):
    trace = CrewAIAdapter().run(loop, mock=True, verbose=False, output_dir=directory)
    if trace.outcome != "verified":
        raise RuntimeError(f"{loop.name}: {trace.outcome}")
    # Keep one ordered receipt per execution, including repeated iterations.
    results = {}
    for step in trace.steps:
        data = step.extensions["crewai"]
        results.setdefault(step.id, []).append(
            (step.agent, data["depends_on"], data["input_sha256"])
        )
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--allow", action="append", default=[], metavar="STEP_ID",
                        help="Permit a change to this task. Repeat for downstream tasks.")
    args = parser.parse_args(argv)
    try:
        # Keep trace files temporary and reserve stdout for one JSON object.
        with TemporaryDirectory() as tmp, redirect_stdout(sys.stderr):
            first, second = parse_file(args.baseline), parse_file(args.candidate)
            before = receipts(first, Path(tmp) / "before")
            after = receipts(second, Path(tmp) / "after")
    except (OSError, ParseError, RuntimeError) as exc:
        print(json.dumps({"status": "error", "reason": str(exc)}))
        return 2

    shared = before.keys() & after.keys()
    changed = {key for key in shared if before[key] != after[key]}
    added = after.keys() - before.keys()
    removed = before.keys() - after.keys()
    unexpected = (added | removed | changed) - set(args.allow)
    print(json.dumps({
        "status": "unexpected" if unexpected else "ok",
        "added": sorted(added),
        "removed": sorted(removed),
        "changed": sorted(changed),
        "unchanged": sorted(shared - changed),
        "unexpected": sorted(unexpected),
    }))
    return int(bool(unexpected))


if __name__ == "__main__":
    sys.exit(main())
