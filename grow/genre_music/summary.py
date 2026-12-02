from dataclasses import asdict
from functools import lru_cache

from django.core.exceptions import ImproperlyConfigured
from django.db.models import Case, IntegerField, Value, When
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from the_music_tree_genre_kit.criteria.track_playlist_rel.tracks_count_annotation import tracks_count_annotation
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks

from grow.genre_music.artist import playlist_counts_from_rows
from grow.genre_music.catalogue import GenreScopedCounts, catalogue_counts
from grow.genre_music.selection import all_genre_selections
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
def _catalogue_projection(rows: tuple, playlist_ids: frozenset):
    # Key the pure projection by every source value, not a process-local version token:
    # uncommitted reads and rollbacks must never poison another request's counts.
    trees = {}
    exact = {}
    selected = set()
    selected_rows = {}
    for playlist, genre, count, tree, _, _ in rows:
        exact[genre] = count
        if genre is not None:
            trees[genre] = tree
        if playlist in playlist_ids:
            selected_rows[playlist] = genre, tree
            if genre is not None:
                selected.add(genre)
    edges = {
        (parent, genre)
        for _, genre, _, _, direct, extra in rows
        for parent in (direct, extra)
        if parent is not None and parent in trees and genre is not None
    }
    graph = trees, edges
    selections = all_genre_selections(trees, edges, genres=selected)
    catalogue = catalogue_counts(exact, graph, selections=selections)
    return graph, selections, catalogue, selected_rows


def genre_playlist_summaries(playlist_ids) -> dict:
    """One statement snapshot for catalogue and actual membership summaries."""
    playlist_ids = frozenset(playlist_ids)
    rows, membership_rows = summary_inputs(playlist_ids)
    graph, selections, catalogue, selected_rows = _catalogue_projection(rows, playlist_ids)
    memberships = playlist_counts_from_rows(membership_rows, graph, selections=selections)
    summaries = {}
    for playlist, (genre, tree) in selected_rows.items():
        scopes = {"global": 0, "regional": 0, "all": 0} if tree == "global" else {"all": 0}
        counts = memberships.get(playlist, GenreScopedCounts(0, scopes))
        summaries[playlist] = {
            **asdict(counts),
            "tracks_count": counts.default_count,
            "catalogue": asdict(catalogue[genre]),
        }
    return summaries


def _summary_map(serializer, instance) -> dict:
    # Full playlist representations share one batched summary map through the DRF request context.
    key = "genre_playlist_summaries"
    if key not in serializer.context:
        parent = serializer.parent
        instances = parent.instance if isinstance(parent, serializers.ListSerializer) else [instance]
        serializer.context[key] = genre_playlist_summaries({item.pk for item in instances})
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
