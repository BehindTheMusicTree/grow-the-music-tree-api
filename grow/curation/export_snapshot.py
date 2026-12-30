from collections.abc import Mapping
from typing import Any

from the_music_tree_grow_contracts.curation_lists import CURATION_LISTS, GENRE_ALIAS_LIST

from grow.curation.edges import edge_csv_row, edge_rules
from grow.curation.place_ids import KEY_SEPARATOR, PLACE_LISTS, resolve_places
from grow.model.curation.CurationEntry import CurationEntry


def alias_revision(entry: CurationEntry) -> list[str]:
    return [str(entry.uuid), (entry.updated_on or entry.created_on).isoformat()]


def curation_export_body() -> tuple[dict[str, Any], dict[str, list[str]]]:
    """The live curation as `GET curation/export/` serves it (every list in CURATION_LISTS order, then `edges`), with
    the revision of each genre alias by key. The caller holds the curation write lock when it compares the result."""
    export: dict[str, Any] = {name: [] for name in CURATION_LISTS}
    revisions: dict[str, list[str]] = {}
    for entry in CurationEntry.objects.all().order_by("list_name", "key"):
        if entry.list_name == GENRE_ALIAS_LIST:
            revisions[entry.key] = alias_revision(entry)
        export[entry.list_name].append(entry.csv_row)
    export["edges"] = [edge_csv_row(r) for r in edge_rules().order_by("item_id", "relation", "target_item_id")]
    return resolve_export_places(export), revisions


def resolve_export_places(export: Mapping[str, Any]) -> dict[str, Any]:
    """`export` with each curated place ID replaced by the current one, and one row per place. An unresolved ID is
    left as written, so the pipeline still reports it."""
    places = {row["place_id"] for name in PLACE_LISTS for row in export.get(name, []) if row["place_id"]}
    resolved = resolve_places(places)
    result = dict(export)
    for name in PLACE_LISTS:
        key_columns = CURATION_LISTS[name].key
        if name not in export:
            continue
        kept: dict[tuple[str, ...], tuple[tuple[bool, str], dict[str, Any]]] = {}
        for row in export[name]:
            stored = row["place_id"]
            current = resolved[stored].effective(stored) if stored else stored
            replaced = {**row, "place_id": current}
            identity = tuple(replaced[column] for column in key_columns)
            rank = (stored != current, KEY_SEPARATOR.join(row[column] for column in key_columns))
            if identity not in kept or rank < kept[identity][0]:
                kept[identity] = (rank, replaced)
        result[name] = [row for _, row in kept.values()]
    return result
