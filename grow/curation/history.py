"""What history snapshots written under earlier names still use: history is never rewritten."""

from the_music_tree_grow_contracts.curation_lists import ITEM_ID_COLUMNS

FORMER_LIST_NAMES = {
    "global_roots": ("canonical_roots",),
    "global_parent_additions": ("canonical_parent_additions",),
    "global_genre_scene": ("canonical_genre_scene",),
    "global_genre_pop_side": ("canonical_genre_pop_side",),
    "forced_global_genres": ("forced_canonical_genres",),
}
"""Per current list, the names it had before migration 0170."""

# Not in `ITEM_ID_COLUMNS`: that set is also the choices of `CurationReviewItem.column`.
HISTORY_ITEM_ID_COLUMNS = ITEM_ID_COLUMNS | {"parent_item_id"}
"""Columns holding an item id in any snapshot, including edge rules from before typed relations."""
