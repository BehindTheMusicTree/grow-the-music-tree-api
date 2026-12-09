from dataclasses import asdict
from functools import lru_cache

from django.core.exceptions import ImproperlyConfigured
from django.db.models import Case, IntegerField, Value, When
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from the_music_tree_genre_kit.criteria.track_playlist_rel.tracks_count_annotation import tracks_count_annotation
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks

from grow.genre_graph.closure import SelectedClosures
from grow.genre_music.artist import playlist_counts_from_rows
from grow.genre_music.catalogue import GenreScopedCounts, catalogue_counts
from grow.genre_music.summary_inputs import summary_inputs
from grow.model.playlist.children.criteria.CriteriaPlaylist import CriteriaPlaylist
from grow.serializer.schema.genre_counts import GenreCountsByScopeSerializer, GenreTreeCatalogueSerializer


def playlist_tracks_count_annotation():
    # Genre summaries replace this field from exact membership buckets; avoid
    # scanning their full relation sets for a value that is immediately discarded.
    return Case(
        When(criteria_playlist__type_id=int(CriteriaTypePks.GENRE), user__isnull=True, then=Value(0)),
        default=tracks_count_annotation(),
        output_field=IntegerField(),
    )


@lru_cache(maxsize=1)
def _catalogue_projection(rows: tuple, playlist_ids: frozenset, selected_closures: SelectedClosures):
    # Key the pure projection by every source value, or by the closure token read in the same statement:
    # uncommitted reads and rollbacks must never poison another request's counts.
    exact = {}
    selected = set()
    selected_rows = {}
    for playlist, genre, count, tree in rows:
        exact[genre] = count
        if playlist in playlist_ids:
            selected_rows[playlist] = genre, tree
            if genre is not None:
                selected.add(genre)
    closures = {}
    for playlist, (genre, _) in selected_rows.items():
        if genre is not None:
            closures[genre] = selected_closures.by_playlist[playlist]
    return catalogue_counts(exact, closures, genres=selected), selected_rows, closures


def genre_playlist_summaries(playlist_ids) -> dict:
    return _summaries_and_parents(playlist_ids)[0]


def _summaries_and_parents(playlist_ids) -> tuple[dict, dict, set]:
    """One statement snapshot for catalogue and actual membership summaries, the selected genres' parents and the
    pks of those genres (whose parents are therefore loaded, even when they have none)."""
    playlist_ids = frozenset(playlist_ids)
    rows, membership_rows, selected_closures, parent_rows, _token = summary_inputs(playlist_ids)
    catalogue, selected_rows, closures = _catalogue_projection(rows, playlist_ids, selected_closures)
    memberships = playlist_counts_from_rows(membership_rows, closures)
    summaries = {}
    for playlist, (genre, tree) in selected_rows.items():
        scopes = {"global": 0, "regional": 0, "all": 0} if tree == "global" else {"all": 0}
        counts = memberships.get(playlist, GenreScopedCounts(0, scopes))
        summaries[playlist] = {
            **asdict(counts),
            "tracks_count": counts.default_count,
            "catalogue": asdict(catalogue[genre]),
        }
    parents: dict = {}
    for child, name, parent in sorted(parent_rows, key=lambda row: (row[1], row[2])):
        parents.setdefault(child, []).append({"uuid": parent, "name": name})
    genres = {genre for genre, _ in selected_rows.values() if genre is not None}
    return summaries, parents, genres


PARENTS_CONTEXT_KEY = "genre_primary_parents"
LOADED_CONTEXT_KEY = "genre_primary_parents_loaded"


def _summary_map(serializer, instance) -> dict:
    # Full playlist representations share one batched summary map through the DRF request context.
    key = "genre_playlist_summaries"
    if key not in serializer.context:
        parent = serializer.parent
        instances = parent.instance if isinstance(parent, serializers.ListSerializer) else [instance]
        serializer.context[key], parents, genres = _summaries_and_parents({item.pk for item in instances})
        # Shared with `GraphPrimaryParentsMixin`, which may have loaded other genres first.
        serializer.context.setdefault(PARENTS_CONTEXT_KEY, {}).update(parents)
        serializer.context.setdefault(LOADED_CONTEXT_KEY, set()).update(genres)
    return serializer.context[key]


class GenrePlaylistSummaryFieldsMixin:
    """Backs the declared summary fields of genre playlist serializers; every served genre playlist has a summary."""

    def _summary(self, instance) -> dict:
        summary = _summary_map(self, instance).get(instance.pk)
        if summary is None:
            raise ImproperlyConfigured(f"No genre summary for playlist {instance.pk}.")
        return summary

    def get_tracks_count(self, instance) -> int:
        return self._summary(instance)["tracks_count"]

    def get_genre_only_tracks_count(self, instance) -> int:
        return self._summary(instance)["genre_only_tracks_count"]

    @extend_schema_field(GenreCountsByScopeSerializer)
    def get_genre_and_subgenres_tracks_count(self, instance) -> dict:
        return self._summary(instance)["genre_and_subgenres_tracks_count"]

    @extend_schema_field(GenreTreeCatalogueSerializer)
    def get_catalogue(self, instance) -> dict:
        return self._summary(instance)["catalogue"]


class GenrePlaylistSummaryMixin:
    def to_representation(self, instance):
        data = super().to_representation(instance)
        criteria_playlist = (
            instance if isinstance(instance, CriteriaPlaylist) else getattr(instance, "criteria_playlist", None)
        )
        if (
            criteria_playlist is None
            or criteria_playlist.type_id != int(CriteriaTypePks.GENRE)
            or instance.user_id is not None
        ):
            return data
        # Minimum identity serializers remain small. Full playlist representations share
        # one batched summary map through the DRF request context, including nested output.
        summary = _summary_map(self, instance).get(instance.pk)
        if summary is not None:
            data.update(summary)
        return data
