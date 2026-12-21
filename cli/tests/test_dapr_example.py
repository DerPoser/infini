"""Regression cases for the receiving check shipped with the Dapr adapter."""

import json
import runpy
import subprocess
import sys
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


def run_example(tmp_path, deliveries, *python_flags):
    return subprocess.run(
        [
            sys.executable,
            *python_flags,
            EXAMPLE / "receiving.py",
            EXAMPLE / "orders.csv",
            deliveries,
            "--output",
            tmp_path,
        ],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=90,
    )


def test_missing_dependencies_are_not_inventory_differences(tmp_path):
    # Isolate the child from both site-packages and PYTHONPATH.
    result = run_example(tmp_path, EXAMPLE / "deliveries.csv", "-I", "-S")
    assert result.returncode == 2, result.stderr
    assert not result.stdout
    assert "[dapr-agents]" in result.stderr
    assert "Traceback" not in result.stderr
    assert not (tmp_path / "run.json").exists()


def run_with_loopfile(tmp_path, contents):
    pytest.importorskip("dapr_agents")
    script = tmp_path / "receiving.py"
    script.write_bytes((EXAMPLE / "receiving.py").read_bytes())
    if contents is not None:
        (tmp_path / "Loopfile.yaml").write_text(contents, encoding="utf-8")
    args = [str(EXAMPLE / name) for name in ("orders.csv", "deliveries.csv")]
    return runpy.run_path(str(script))["main"]([*args, "--output", str(tmp_path)])


@pytest.mark.parametrize("contents", [None, "LOOPFILE: [", "name: incomplete"])
def test_missing_or_invalid_loopfile(tmp_path, contents, capsys):
    code = run_with_loopfile(tmp_path, contents)
    out, err = capsys.readouterr()
    assert code == 2 and not out
    assert "Receiving check failed" in err
    assert not (tmp_path / "run.json").exists()


def test_missing_report_is_not_a_match(tmp_path, capsys):
    # A valid workflow may still omit the application-specific report step.
    loop = (EXAMPLE / "Loopfile.yaml").read_text(encoding="utf-8")
    code = run_with_loopfile(tmp_path, loop.replace("id: reconcile", "id: alternate"))
    out, err = capsys.readouterr()
    assert code == 2 and not out
    assert "report.json" in err


def test_offsetting_errors_and_split_deliveries(tmp_path):
    pytest.importorskip("dapr_agents")
    result = run_example(tmp_path, EXAMPLE / "deliveries.csv")
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout) == {
        "checked": 3,
        "differences": [
            {"sku": "roller", "ordered": 3, "received": 2, "delta": -1},
            {"sku": "tray", "ordered": 2, "received": 3, "delta": 1},
        ],
    }
    trace = json.loads((tmp_path / "run.json").read_text())
    assert trace["engine"]["type"] == "dapr-agents"
    assert trace["extensions"]["dapr-agents"]["mock"] is False
    assert trace["outcome"] == "verified"
    assert [s["id"] for s in trace["steps"]] == ["orders", "deliveries", "reconcile"]
    assert [s["extensions"]["dapr-agents"]["tool"] for s in trace["steps"]] == [
        "read_orders",
        "read_deliveries",
        "compare_totals",
    ]


def test_receiving_exit_codes(tmp_path, capsys):
    pytest.importorskip("dapr_agents")
    path = tmp_path / "received.csv"
    args = [str(EXAMPLE / "orders.csv"), str(path), "--output", str(tmp_path)]
    path.write_text("sku,quantity\ntray,2\nbrush,5\nroller,3\n", encoding="utf-8")
    result = run_example(tmp_path, path)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"checked": 3, "differences": []}

    path.write_text("sku,quantity\n", encoding="utf-8")
    assert receiving["main"](args) == 1
    report = json.loads(capsys.readouterr().out)
    assert [item["delta"] for item in report["differences"]] == [-5, -3, -2]

    path.write_text("sku,quantity\nprimer,3\n", encoding="utf-8")
    assert receiving["main"](args) == 1
    extra = json.loads(capsys.readouterr().out)["differences"][1]
    assert extra == {"sku": "primer", "ordered": 0, "received": 3, "delta": 3}

    path.write_text("wrong,header\n", encoding="utf-8")
    result = run_example(tmp_path, path)
    assert result.returncode == 2, result.stderr
    assert not result.stdout
    assert "Receiving check failed" in result.stderr
    assert "Traceback" not in result.stderr
    assert json.loads((tmp_path / "run.json").read_text())["outcome"] == "error"
