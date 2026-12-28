import csv
import importlib.util
import json
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "compare_place_seeds", Path(__file__).resolve().parents[2] / "scripts" / "compare_place_seeds.py"
)
compare_place_seeds = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(compare_place_seeds)


def write(path: Path, places: dict) -> Path:
    path.write_text(json.dumps({"schemaVersion": 1, "places": places}), encoding="utf-8")
    return path


def test_lists_each_difference_and_counts_them(tmp_path, capsys):
    staging = write(
        tmp_path / "staging.json",
        {"Q1": {"label": "Same"}, "Q2": {"label": "New"}, "Q3": {"label": "Staging only"}},
    )
    prod = write(
        tmp_path / "prod.json",
        {"Q1": {"label": "Same"}, "Q2": {"label": "Old", "root": True}, "Q4": {"label": "Prod only"}},
    )
    output = tmp_path / "diff.csv"

    compare_place_seeds.main([str(staging), str(prod), "--output", str(output)])

    with output.open(encoding="utf-8", newline="") as file:
        rows = [tuple(row.values()) for row in csv.DictReader(file)]
    assert rows == [
        ("Q2", "New", "changed", "label", '"New"', '"Old"'),
        ("Q2", "New", "changed", "root", "", "true"),
        ("Q3", "Staging only", "only_staging", "", "", ""),
        ("Q4", "Prod only", "only_prod", "", "", ""),
    ]
    assert capsys.readouterr().out.splitlines() == [
        "only_staging: 1 places",
        "only_prod: 1 places",
        "changed: 1 places",
        "field label: 1",
        "field root: 1",
    ]


@pytest.mark.parametrize("content", ["not json", "[]", '{"schemaVersion": 2, "places": {}}'])
def test_refuses_a_file_that_is_not_a_place_reference(tmp_path, content):
    bad = tmp_path / "bad.json"
    bad.write_text(content, encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        compare_place_seeds.main([str(bad), str(bad), "--output", str(tmp_path / "diff.csv")])
    assert error.value.code
    assert not (tmp_path / "diff.csv").exists()
