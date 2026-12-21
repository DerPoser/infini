"""Regression cases for the receiving check shipped with the Dapr adapter."""

import json
import runpy
from pathlib import Path

import pytest

EXAMPLE = Path(__file__).resolve().parents[2] / "adapters/dapr-agents/examples"
receiving = runpy.run_path(str(EXAMPLE / "receiving.py"))


@pytest.mark.parametrize(
    "rows",
    ["", ",1", "brush,0", "brush,-2", "brush,1.5", "brush,1,2"],
)
def test_invalid_order(tmp_path, rows):
    path = tmp_path / "order.csv"
    path.write_text("sku,quantity\n" + rows, encoding="utf-8")
    with pytest.raises(ValueError):
        receiving["totals"](path)


def test_skus_are_text_and_case_sensitive(tmp_path):
    path = tmp_path / "order.csv"
    path.write_text(
        'sku,quantity\n"kit,1",2\n007,4\n7,1\nA,2\na,3\n A ,4\n',
        encoding="utf-8-sig",
    )
    assert receiving["totals"](path) == {"kit,1": 2, "007": 4, "7": 1, "A": 6, "a": 3}


def test_offsetting_errors_and_split_deliveries(tmp_path, capsys):
    pytest.importorskip("dapr_agents")
    code = receiving["main"](
        [str(EXAMPLE / name) for name in ("orders.csv", "deliveries.csv")]
        + ["--output", str(tmp_path)]
    )
    assert code == 1
    assert json.loads(capsys.readouterr().out) == {
        "checked": 3,
        "differences": [
            {"sku": "roller", "ordered": 3, "received": 2, "delta": -1},
            {"sku": "tray", "ordered": 2, "received": 3, "delta": 1},
        ],
    }
    trace = json.loads((tmp_path / "run.json").read_text())
    assert trace["engine"]["type"] == "dapr-agents"
    assert trace["outcome"] == "verified"
    assert [s["id"] for s in trace["steps"]] == ["orders", "deliveries", "reconcile"]


def test_receiving_exit_codes(tmp_path, capsys):
    pytest.importorskip("dapr_agents")
    path = tmp_path / "received.csv"
    args = [str(EXAMPLE / "orders.csv"), str(path), "--output", str(tmp_path)]
    path.write_text("sku,quantity\ntray,2\nbrush,5\nroller,3\n", encoding="utf-8")
    assert receiving["main"](args) == 0
    assert json.loads(capsys.readouterr().out)["differences"] == []

    path.write_text("sku,quantity\n", encoding="utf-8")
    assert receiving["main"](args) == 1
    report = json.loads(capsys.readouterr().out)
    assert [item["delta"] for item in report["differences"]] == [-5, -3, -2]

    path.write_text("sku,quantity\nprimer,3\n", encoding="utf-8")
    assert receiving["main"](args) == 1
    extra = json.loads(capsys.readouterr().out)["differences"][1]
    assert extra == {"sku": "primer", "ordered": 0, "received": 3, "delta": 3}

    path.write_text("wrong,header\n", encoding="utf-8")
    assert receiving["main"](args) == 2
    assert not capsys.readouterr().out
