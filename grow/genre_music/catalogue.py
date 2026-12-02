from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

from grow.genre_music.selection import SubgenreScope


@dataclass
class GenreScopedCounts:
    genre_only_tracks_count: int
    genre_and_subgenres_tracks_count: dict[str, int]

    @property
    def default_count(self):
        values = self.genre_and_subgenres_tracks_count
        return values.get("global", values["all"])


def catalogue_counts(
    exact: dict, closures: Mapping[UUID, Mapping[SubgenreScope, frozenset[UUID]]], *, genres=None
) -> dict:
    """Project exact catalogue counts onto each genre's graph closures (all genres unless `genres` is given)."""
    result = {}
    for genre in closures if genres is None else genres:
        scopes = closures[genre]
        values = {scope.value: sum(exact[node] for node in exact.keys() & nodes) for scope, nodes in scopes.items()}
        result[genre] = GenreScopedCounts(exact.get(genre, 0), values)
    genreless = exact.get(None, 0)
    result[None] = GenreScopedCounts(genreless, {"all": genreless})
    return result
