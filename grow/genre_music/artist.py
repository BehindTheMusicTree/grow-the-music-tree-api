from collections import defaultdict
from collections.abc import Mapping
from uuid import UUID

from django.db.models import Count
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks

from grow.genre_graph.closure import GenreSelections, genre_selections
from grow.genre_music.catalogue import GenreScopedCounts, catalogue_counts
from grow.genre_music.selection import SubgenreScope
from grow.model.song.Song import Song


def artist_exact_counts(artist_id: UUID) -> dict:
    """The artist's canonical songs per assigned genre, None for genreless songs."""
    return dict(
        Song.objects.filter(user__isnull=True, artists=artist_id)
        .order_by()
        .values_list("membership_genre_id")
        .annotate(count=Count("pk", distinct=True))
    )


def artist_nonzero_catalogue_counts(exact: dict, selections: GenreSelections) -> dict:
    """Scoped counts for the only genres that can be nonzero: assigned genres and their ancestors."""
    affected = {ancestor for genre in exact if genre is not None for ancestor in selections.ancestors[genre]}
    return catalogue_counts(exact, selections.selections, genres=affected)


def artist_catalogue_counts(artist_id: UUID, selections: GenreSelections | None = None) -> dict:
    """Scoped counts for every genre, zero-filled."""
    selections = selections if selections is not None else genre_selections()
    counts = {
        genre: GenreScopedCounts(0, {"global": 0, "regional": 0, "all": 0} if tree == "global" else {"all": 0})
        for genre, tree in selections.tree_names.items()
    }
    counts.update(artist_nonzero_catalogue_counts(artist_exact_counts(artist_id), selections))
    return counts


def playlist_counts(
    artist_id: UUID | None,
    selections: GenreSelections | None = None,
    playlist_id: UUID | None = None,
    *,
    playlist_ids=None,
) -> dict:
    queryset = TrackPlaylistRel.objects.filter(
        user__isnull=True,
        track__user__isnull=True,
        playlist__user__isnull=True,
        playlist__criteria_playlist__type_id=int(CriteriaTypePks.GENRE),
    )
    if artist_id is not None:
        queryset = queryset.filter(track__artists=artist_id)
    if playlist_id is not None:
        queryset = queryset.filter(playlist_id=playlist_id)
    if artist_id is None:
        from grow.model.playlist.GenreMembershipCount import GenreMembershipCount

        buckets = GenreMembershipCount.objects.all()
        if playlist_ids is not None:
            buckets = buckets.filter(playlist_id__in=playlist_ids)
        if playlist_id is not None:
            buckets = buckets.filter(playlist_id=playlist_id)
        rows = buckets.values_list(
            "playlist_id", "playlist__criteria_playlist__criteria_id", "genre_id", "tracks_count"
        )
    else:
        rows = (
            queryset.order_by()
            .values_list(
                "playlist__uuid", "playlist__criteria_playlist__criteria_id", "track__song__membership_genre_id"
            )
            .annotate(count=Count("pk", distinct=True))
        )
    return playlist_counts_from_rows(rows, (selections if selections is not None else genre_selections()).selections)


def playlist_counts_from_rows(rows, closures: Mapping[UUID, Mapping[SubgenreScope, frozenset[UUID]]]) -> dict:
    """Project already-loaded exact membership buckets without another database read."""
    grouped = defaultdict(dict)
    owners = {}
    for playlist, genre, track_genre, count in rows:
        grouped[playlist][track_genre] = count
        owners[playlist] = genre
    result = {}
    for playlist, counts in grouped.items():
        genre = owners[playlist]
        direct = counts.get(genre, 0)
        if genre is None:
            values = {"all": direct}
        else:
            values = {
                scope.value: sum(counts[node] for node in counts.keys() & nodes)
                for scope, nodes in closures[genre].items()
            }
        result[playlist] = GenreScopedCounts(direct, values)
    return result
