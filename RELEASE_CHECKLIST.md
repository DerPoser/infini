# Release Checklist — `infini-cli==1.2.0`

**Status:** Prepared on `main` (`84b828f`), awaiting owner approval before publishing to PyPI (`1.1.0` is currently `latest` on PyPI). Do **not** publish or push tags without explicit owner approval.

---

## 1. Pre-Publish Verification (Measured 2026-12-15)

| Check | Result | Command |
| --- | --- | --- |
| Package version (`pyproject.toml`) | `1.2.0` | `pyproject.toml` (`name = "infini-cli"`) |
| Test suite | **`70 passed, 1 skipped`** (`6.91s`) | `uv run --python 3.12 --with-editable . --with pytest pytest -q` |
| Distribution build | Clean: `infini_cli-1.2.0-py3-none-any.whl` (89 KB), `infini_cli-1.2.0.tar.gz` (78 KB) | `uv build --out-dir dist/` |

## 2. Publish Command (STOP — Owner Approval Required)

```bash
# Confirm README reflects 1.2.0 as published BEFORE tagging/uploading
git tag -a v1.2.0 -m "Release infini-cli 1.2.0"
git push origin main --tags

# Publish to PyPI (or via GitHub Release workflow if configured)
uv build --out-dir dist/
twine upload dist/infini_cli-1.2.0*
```

## 3. Post-Publish Clean Verification

```bash
python3 -m venv /tmp/infini-verify && /tmp/infini-verify/bin/pip install infini-cli==1.2.0
/tmp/infini-verify/bin/infini --version
```
