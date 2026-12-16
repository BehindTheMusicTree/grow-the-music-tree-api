from typing import Any

from the_music_tree_grow_contracts.curation_lists import CURATION_LISTS, GENRE_ALIAS_LIST

from grow.curation.edges import edge_csv_row, edge_rules
from grow.model.curation.CurationEntry import CurationEntry


def alias_revision(entry: CurationEntry) -> list[str]:
    return [str(entry.uuid), (entry.updated_on or entry.created_on).isoformat()]


def curation_export_body() -> tuple[dict[str, Any], dict[str, list[str]]]:
    """The live curation as `GET curation/export/` serves it (every list in CURATION_LISTS order, then `edges`), with
    the revision of each genre alias by key. The caller holds the curation write lock when it compares the result."""
    export: dict[str, Any] = {name: [] for name in CURATION_LISTS}
    revisions: dict[str, list[str]] = {}
    for entry in CurationEntry.objects.filter(user=None).order_by("list_name", "key"):
        if entry.list_name == GENRE_ALIAS_LIST:
            revisions[entry.key] = alias_revision(entry)
        export[entry.list_name].append(entry.csv_row)
    export["edges"] = [edge_csv_row(r) for r in edge_rules().order_by("item_id", "relation", "target_item_id")]
    return export, revisions
