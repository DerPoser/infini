# Three CrewAI checks for code review

Use [impact.py](impact.py) to compare a proposed Loopfile with its baseline.
It runs both through native CrewAI tasks using a local deterministic model.
It compares task inputs, agent assignments and dependency lists. It cannot
judge the quality of generated text or make a release decision.

From the repository root, install the extra and prepare a temporary file.
Run the examples in the same Bash session with a writable home directory.

```bash
python -m pip install -e '.[dev,crewai]'
d=adapters/crewai/examples
candidate=$(mktemp)
trap 'rm -f "$candidate"' EXIT
```

## 1. Keep a version bump free of prompt edits

In a [changelog workflow](crewai-loop.yaml), updating metadata should leave
the editor's task untouched. Require an empty change list.

```bash
base="$d/crewai-loop.yaml"
sed 's/^version: 1.0.0$/version: 1.0.1/' "$base" > "$candidate"
python "$d/impact.py" "$base" "$candidate"
```

Expect exit 0 with `draft` in `unchanged`.

## 2. Catch a change that reaches the next shift

The [incident handoff](incident-handoff-loop.yaml) passes the analyst's
timeline to the coordinator. Approve only the analyst's edit to see which
other task receives new input.

```bash
base="$d/incident-handoff-loop.yaml"
sed 's/extract_timeline/extract_utc_timeline/' "$base" > "$candidate"
python "$d/impact.py" "$base" "$candidate" --allow timeline
```

Expect exit 1. Both tasks change and `unexpected` contains only `handoff`.
If the coordinator should receive the revised timeline, rerun with
`--allow timeline --allow handoff` for exit 0.

## 3. Detect a missing release check at the join

In the [release review](release-review-loop.yaml), both checks can still
run even if a reviewer stops receiving the latency result. Drop that edge
and require the reviewer's inputs to remain unchanged.

```bash
base="$d/release-review-loop.yaml"
sed 's/depends_on: \[errors, latency\]/depends_on: [errors]/' "$base" > "$candidate"
python "$d/impact.py" "$base" "$candidate"
```

Expect exit 1. Only `review` changes. Both `errors` and `latency` stay
unchanged. Restore the dependency before merging.

In CI, pass the two revisions directly and preserve the exit code. Exit 2
means the comparison failed to complete. To exercise all three cases
including the expected rejections, run
`python -m pytest -q cli/tests/test_crewai_examples.py`.
