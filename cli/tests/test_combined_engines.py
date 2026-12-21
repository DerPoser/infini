"""Prevent cross-certification when both optional adapters are present."""
from pathlib import Path

import pytest
from infini.certify import certify

ADAPTERS = Path(__file__).resolve().parents[2] / "adapters"


@pytest.mark.parametrize("name,other", [("crewai", "dapr-agents"), ("dapr-agents", "crewai")])
def test_engine_selection(name, other, tmp_path):
    suite = tmp_path / "empty"
    suite.mkdir()
    adapter = ADAPTERS / name
    report = certify(adapter, conformance_dir=suite, output_dir=tmp_path)
    assert report.engine == name
    with pytest.raises(ValueError, match="cannot be certified"):
        certify(adapter, engine=other, conformance_dir=suite, output_dir=tmp_path)


@pytest.mark.parametrize("name,other", [("crewai", "dapr-agents"), ("dapr-agents", "crewai")])
def test_conflicting_native_names(name, other, tmp_path):
    (tmp_path / "adapter.yaml").write_text(
        f"adapter: {{name: {name}}}\nengine: {{type: {other}}}\n"
    )
    with pytest.raises(ValueError, match="incompatible engine"):
        certify(tmp_path, output_dir=tmp_path)
    assert not (tmp_path / f"{name}.json").exists()
