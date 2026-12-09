from collections.abc import Iterable
from typing import Any


def genre_item_ids(index: dict[str, Any], *, include_traditions: bool = True) -> set[str]:
    """Collect map genre, overview and genre-home IDs. Genealogy traditions need not exist in Grow's genre catalogue.
    A genre may only have homes (a global genre listed on no region), and an archived index has no `genreHomes`."""
    item_ids: set[str] = set(index.get("genreHomes", ()))
    for region in index["regions"]:
        item_ids.update(
            genre["itemId"] for genre in region["genres"] if include_traditions or genre["relation"] != "tradition"
        )
        for key in ("overviewItemId", "inheritedOverviewItemId"):
            if region.get(key):
                item_ids.add(region[key])
    return item_ids


def serialize_lexicon(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "itemId": row["item_id"],
            "uuid": str(row["uuid"]),
            "name": row["name"],
            "treeName": row["tree_name"],
            "genrePlaylistUuid": str(row["genre_playlist_uuid"]) if row["genre_playlist_uuid"] else None,
            "isUmbrella": row["is_umbrella"],
            "viewsCount": row["views_count"],
        }
        for row in rows
    ]
