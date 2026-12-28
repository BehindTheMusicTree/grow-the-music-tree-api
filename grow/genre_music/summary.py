from dataclasses import asdict
from functools import lru_cache

from grow.genre_graph.closure import SelectedClosures
from grow.genre_graph.parents import ClassificationLinks
from grow.genre_music.catalogue import catalogue_counts
from grow.genre_music.summary_inputs import summary_inputs


@lru_cache(maxsize=1)
def _catalogue_projection(rows: tuple, genre_ids: frozenset, selected_closures: SelectedClosures):
    # Key the pure projection by every source value, or by the closure token read in the same statement:
    # uncommitted reads and rollbacks must never poison another request's counts.
    exact = {}
    closures = {}
    for genre, count, _tree in rows:
        exact[genre] = count
        if genre in genre_ids:
            closures[genre] = selected_closures.by_genre[genre]
    return catalogue_counts(exact, closures, genres=closures)


def summaries_and_links(genre_ids) -> tuple[dict, ClassificationLinks, set]:
    """One statement snapshot for the catalogue summaries, the selected genres' classification and the pks of those
    genres (whose classification is therefore loaded, even when empty)."""
    genre_ids = frozenset(genre_ids)
    rows, selected_closures, links, _token = summary_inputs(genre_ids)
    catalogue = _catalogue_projection(rows, genre_ids, selected_closures)
    genres = {genre for genre in catalogue if genre is not None}
    return {genre: {"catalogue": asdict(catalogue[genre])} for genre in genres}, links, genres


LINKS_CONTEXT_KEY = "genre_classification_links"
LOADED_CONTEXT_KEY = "genre_classification_links_loaded"


def context_links(context: dict) -> ClassificationLinks:
    """The classification loaded so far in this serialization."""
    return context.setdefault(LINKS_CONTEXT_KEY, ClassificationLinks.empty())
