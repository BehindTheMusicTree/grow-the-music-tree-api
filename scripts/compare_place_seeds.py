"""List the differences between two `place_reference` documents (staging and production seeds), standard library only.

Usage: python3 scripts/compare_place_seeds.py <staging.json> <prod.json> --output diff.csv
"""

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

COLUMNS = ("place_id", "label", "change", "field", "staging", "prod")


def load_places(path: Path) -> dict:
    document = json.loads(path.read_bytes())
    if (
        not isinstance(document, dict)
        or document.get("schemaVersion") != 1
        or not isinstance(document.get("places"), dict)
    ):
        raise ValueError(f"{path} is not a version 1 place_reference document")
    return document["places"]


def _compact(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def differences(staging: dict, prod: dict) -> list[dict]:
    rows = []
    for place_id in sorted(staging.keys() | prod.keys()):
        first, second = staging.get(place_id), prod.get(place_id)
        row = {
            "place_id": place_id,
            "label": (first or second).get("label", ""),
            "field": "",
            "staging": "",
            "prod": "",
        }
        if first is None or second is None:
            rows.append({**row, "change": "only_prod" if first is None else "only_staging"})
            continue
        for field in sorted(first.keys() | second.keys()):
            values = [_compact(place[field]) if field in place else "" for place in (first, second)]
            if values[0] != values[1]:
                rows.append({**row, "change": "changed", "field": field, "staging": values[0], "prod": values[1]})
    return rows


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("staging", type=Path)
    parser.add_argument("prod", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        rows = differences(load_places(args.staging), load_places(args.prod))
    except (OSError, ValueError) as e:
        sys.exit(str(e))
    with args.output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    changes = Counter()
    for _, change in {(row["place_id"], row["change"]) for row in rows}:
        changes[change] += 1
    fields = Counter(row["field"] for row in rows if row["field"])
    for change in ("only_staging", "only_prod", "changed"):
        print(f"{change}: {changes[change]} places")
    for field, count in sorted(fields.items()):
        print(f"field {field}: {count}")


if __name__ == "__main__":
    main()
