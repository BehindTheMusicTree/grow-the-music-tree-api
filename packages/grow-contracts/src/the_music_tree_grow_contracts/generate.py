"""Writes `curation_export.schema.json` from the curation list specs.

Describes the `GET /v1/curation/export/` response: CSV-ready rows, so every field is a string,
booleans being "true" or "" and a blank optional field "". Every column is present in every row.
"""

import json
from typing import Any

from the_music_tree_grow_contracts import SCHEMAS_DIR
from the_music_tree_grow_contracts.curation_lists import (
    COLUMN_CHOICES,
    CURATION_LISTS,
    EDGE_ACTIONS,
    EDGE_COLUMNS,
    EDGE_RELATIONS,
    ENTITY_ID_PATTERN,
    GENRE_ALIAS_LIST,
    GENRE_RETIREMENT_WAVE_APPROVALS_LIST,
    GRAPH_ITEM_ID_PATTERN,
    GRAPH_LISTS,
    IDENTITY_LANGUAGES_LIST,
    ISO_3166_CODE_PATTERN,
    ISO_3166_QIDS_LIST,
    ITEM_ID_PATTERN,
    LANGUAGE_CODE_PATTERN,
    QID_ENTITY_LISTS,
    SHA256_PATTERN,
)
from the_music_tree_grow_contracts.curation_lists import (
    QID_PATTERN as STRICT_QID_PATTERN,
)

SCHEMA_PATH = SCHEMAS_DIR / "curation_export.schema.json"
SCHEMA_ID = (
    "https://raw.githubusercontent.com/BehindTheMusicTree/grow-the-music-tree-api/main/"
    "packages/grow-contracts/src/the_music_tree_grow_contracts/schemas/curation_export.schema.json"
)
QID_PATTERN = r"Q[0-9]+"
INT_PATTERN = r"\s*(?:-?[1-9][0-9]*|0)\s*"


def _object(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
        "additionalProperties": False,
    }


def _rows(row: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": row}


def _non_empty() -> dict[str, Any]:
    return {"type": "string", "minLength": 1}


def _column_pattern(list_name: str, column: str, kind: str) -> str | None:
    if list_name == ISO_3166_QIDS_LIST and column == "code":
        return ISO_3166_CODE_PATTERN + r"(?![\s\S])"
    if list_name == IDENTITY_LANGUAGES_LIST and column == "language_code":
        return LANGUAGE_CODE_PATTERN + r"(?![\s\S])"
    if list_name == GENRE_RETIREMENT_WAVE_APPROVALS_LIST and column == "fingerprint":
        return SHA256_PATTERN + r"(?![\s\S])"
    if kind == "item_id":
        graph_id = list_name in GRAPH_LISTS or (list_name == GENRE_ALIAS_LIST and column == "target_item_id")
        return GRAPH_ITEM_ID_PATTERN if graph_id else ITEM_ID_PATTERN
    if kind == "qid":
        return STRICT_QID_PATTERN + r"(?![\s\S])"
    if kind == "tradition_id":
        return QID_PATTERN
    if kind == "entity_id":
        return QID_PATTERN if list_name in QID_ENTITY_LISTS else ENTITY_ID_PATTERN
    return INT_PATTERN if kind == "int" else None


def _column_schema(list_name: str, column: str, kind: str, optional: bool) -> dict[str, Any]:
    if kind == "bool":
        return {"type": "string", "enum": ["true", ""]}
    choices = COLUMN_CHOICES.get(list_name, {}).get(column)
    if choices:
        return {"type": "string", "enum": [*choices, ""] if optional else list(choices)}
    pattern = _column_pattern(list_name, column, kind)
    if pattern is None:
        return {"type": "string"} if optional else _non_empty()
    return {"type": "string", "pattern": f"^(?:{pattern}){'?' if optional else ''}$"}


def _list_schema(list_name: str) -> dict[str, Any]:
    specs = CURATION_LISTS[list_name].column_specs(list_name)
    row = _object({s["name"]: _column_schema(list_name, s["name"], s["kind"], s["optional"]) for s in specs})
    if list_name == ISO_3166_QIDS_LIST:
        # `wikidata_id` is filled exactly when `decision` is `map`; `unmapped` leaves it empty.
        row["allOf"] = [
            {
                "if": {"properties": {"decision": {"const": "map"}}, "required": ["decision"]},
                "then": {
                    "required": ["wikidata_id"],
                    "properties": {
                        "wikidata_id": {"type": "string", "pattern": f"^(?:{STRICT_QID_PATTERN}(?![\\s\\S]))$"}
                    },
                },
            },
            {
                "if": {"properties": {"decision": {"const": "unmapped"}}, "required": ["decision"]},
                "then": {"required": ["wikidata_id"], "properties": {"wikidata_id": {"const": ""}}},
            },
        ]
    return _rows(row)


def _edge_schema() -> dict[str, Any]:
    columns = {
        "decision_id": _non_empty(),
        "item_id": _non_empty(),
        "relation": {"type": "string", "enum": list(EDGE_RELATIONS)},
        "target_item_id": _non_empty(),
        "action": {"type": "string", "enum": list(EDGE_ACTIONS)},
        "reason": {"type": "string"},
    }
    return _object({column: columns[column] for column in EDGE_COLUMNS})


def build_curation_export_schema() -> dict[str, Any]:
    properties: dict[str, Any] = {name: _list_schema(name) for name in CURATION_LISTS}
    properties["edges"] = _rows(_edge_schema())
    properties["exported_on"] = {"type": "string", "format": "date-time"}
    required = list(properties)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": "Curation export",
        **_object(properties, required),
    }


def render() -> str:
    return json.dumps(build_curation_export_schema(), indent=2) + "\n"


if __name__ == "__main__":
    SCHEMA_PATH.write_text(render(), encoding="utf-8")
