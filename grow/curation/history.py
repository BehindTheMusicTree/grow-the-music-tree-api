"""What history snapshots written under earlier names still use: history is never rewritten."""

from the_music_tree_grow_contracts.curation_lists import ITEM_ID_COLUMNS

FORMER_LIST_NAMES = {
    "global_roots": ("canonical_roots",),
    "genre_additions": (
        "global_parent_additions",
        "canonical_parent_additions",
        "regional_overview_additions",
        "local_identities",
    ),
    "global_genre_scene": ("canonical_genre_scene",),
    "global_genre_pop_side": ("canonical_genre_pop_side",),
    "forced_global_genres": ("forced_canonical_genres", "canonical_overrides"),
    "umbrella_non_stylistic_genres": ("non_stylistic_genres", "umbrella_canonical_genres"),
    "umbrella_stylistic_genres": ("umbrella_genres",),
    "song_genre": ("recording_genre",),
    "essential_songs": ("essential_tracks",),
    "regional_overview_types": ("overview_status_overrides",),
}
"""Per current list, every name it was renamed from. Lists that were split or turned into edge rules are not renames; `genre_additions` merges three lists."""

# Not in `ITEM_ID_COLUMNS`: that set is also the choices of `CurationReviewItem.column`.
HISTORY_ITEM_ID_COLUMNS = ITEM_ID_COLUMNS | {"parent_item_id", "parent_id", "child_item_id", "origin_item_id"}
"""Columns holding an item id in any snapshot, including edge rules from before typed relations."""
