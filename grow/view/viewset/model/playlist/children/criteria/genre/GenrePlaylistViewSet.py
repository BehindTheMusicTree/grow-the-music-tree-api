import logging
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.core.cache import cache
from django.db.models import Count, F, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponse, HttpResponseNotModified
from django.utils.http import parse_etags
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from redis.exceptions import RedisError
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.request import Request
from the_music_tree_api_kit.view.viewset.model.AppModelViewSet import UUID_PATTERN
from the_music_tree_genre_kit.criteria.CriteriaTreeName import CriteriaTreeName
from the_music_tree_genre_kit.criteria.Fields import Fields as FilterFields
from the_music_tree_genre_kit.criteria.playlist.CriterialessPlaylistNames import CriterialessPlaylistNames
from the_music_tree_genre_kit.criteria.selection.coverage import (
    CriteriaCoverage,
    parse_coverage,
)
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel
from the_music_tree_genre_kit.criteria.track_playlist_rel.tracks_count_annotation import tracks_count_annotation
from the_music_tree_genre_kit.filtering.set.criteria_playlist.CriteriaPlaylistFilterSet import CriteriaPlaylistFilterSet
from the_music_tree_genre_kit.playlist.Playlist import Playlist
from the_music_tree_genre_kit.track.Track import Track
from the_music_tree_genre_kit.view.viewset.playlist.PlaylistTracksActionMixin import FROM_QUERY_PARAM

from grow.genre_graph.snapshot import graph_snapshot
from grow.genre_music.artist import artist_catalogue_counts, playlist_counts
from grow.genre_music.catalogue import GenreScopedCounts, catalogue_counts
from grow.genre_music.selection import genre_tree_snapshot, parse_subgenres
from grow.genre_music.selection_query import selected_genres_query
from grow.genre_music.summary_inputs import catalogue_count_annotation
from grow.model.artist.Artist import Artist
from grow.model.criteria.Criteria import Criteria
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from grow.model.playlist.GenreMembershipCount import GenreMembershipCount
from grow.query_expressions import InSubquery
from grow.serializer.model.playlist.children.criteria.genre.output.detailed import GenrePlaylistDetailedSerializer
from grow.serializer.model.playlist.children.criteria.genre.output.simple import GenrePlaylistSimpleSerializer
from grow.serializer.model.playlist.children.criteria.output.simple import CriteriaPlaylistSimpleSerializer
from grow.serializer.model.track_playlist_rel.output.in_page import TrackPlaylistRelInPageSerializer
from grow.serializer.schema.genre import GenrePlaylistTreeRowSerializer
from grow.view.pagination.PlaylistTracksPagination import PlaylistTracksPagination
from grow.view.viewset.model.playlist.children.criteria.CriteriaPlaylistViewSet import CriteriaPlaylistViewSet
from grow.view.viewset.model.playlist.RegionPlaylistTracksMixin import (
    FROM_TRACK_PARAMETER,
    TRACKS_DESCRIPTION,
    blocked_restricted_songs,
)
from grow.youtube_regions import viewer_country

TREE_CACHE_TTL = timedelta(days=7).total_seconds()

logger = logging.getLogger(__name__)
_datetime = serializers.DateTimeField().to_representation


def _parents_by_child(m2m) -> tuple[dict, list]:
    parents: dict = {}
    edges = []
    for child_id, parent_id, uuid, name in m2m.through.objects.order_by(
        "from_criteria_id", "to_criteria_id"
    ).values_list("from_criteria_id", "to_criteria_id", "to_criteria__uuid", "to_criteria___name"):
        parents.setdefault(child_id, []).append({"uuid": uuid, "name": name})
        edges.append((parent_id, child_id))
    return parents, edges


def _tree_rows(queryset, artist_id: UUID | None = None) -> list[dict]:
    """CriteriaPlaylistSimpleSerializer's output from plain .values() rows: hydrating ~1.7k model graphs cost ~2s."""
    additional, extra_edges = _parents_by_child(Criteria.additional_primary_parents)
    secondary, _ = _parents_by_child(Criteria.secondary_parents)
    playlists = list(
        queryset.annotate(tracks_count=tracks_count_annotation()).values(
            "uuid",
            "created_on",
            "updated_on",
            "tracks_count",
            "views_count",
            "criteria_id",
            "criteria__uuid",
            "criteria___name",
            "criteria__created_on",
            "criteria__tree_name",
            "criteria__parent_id",
            "criteria__parent__uuid",
            "criteria__parent___name",
            "criteria__parent__criteria_playlist__uuid",
            "criteria__root___name",
            "criteria__root__criteria_playlist__uuid",
            "criteria__genre__side",
            "criteria__genre__wikidata_id",
            "criteria__genre__is_unaccepted_root",
            "criteria__genre__is_umbrella",
            "criteria__genre__scene",
        )
    )
    if artist_id is not None:
        snapshot = genre_tree_snapshot()
        songs_counts = artist_catalogue_counts(artist_id, snapshot)
        graph: tuple = snapshot.tree_names, snapshot.primary_edges
    else:
        all_genres = list(
            GenrePlaylist.objects.filter(user__isnull=True)
            .annotate(catalogue_count=catalogue_count_annotation())
            .values_list("criteria_id", "catalogue_count", "criteria__tree_name", "criteria__parent_id")
        )
        trees = {genre: tree for genre, _, tree, _ in all_genres if genre is not None}
        edges = [(parent, genre) for genre, _, _, parent in all_genres if genre is not None and parent in trees]
        edges.extend((parent, child) for parent, child in extra_edges if parent in trees and child in trees)
        graph = trees, edges
        songs_counts = catalogue_counts({genre: count for genre, count, _, _ in all_genres}, graph)
    membership_counts = playlist_counts(artist_id, graph)
    rows = []
    for r in playlists:
        criteria_id = r["criteria_id"]
        name = r["criteria___name"] if criteria_id else CriterialessPlaylistNames.GENRE
        criteria = parent = None
        root = {"uuid": r["uuid"], "name": name}
        if criteria_id:
            criteria_parent = None
            if r["criteria__parent_id"]:
                criteria_parent = {"uuid": r["criteria__parent__uuid"], "name": r["criteria__parent___name"]}
                parent = {"uuid": r["criteria__parent__criteria_playlist__uuid"], "name": r["criteria__parent___name"]}
                root = {"uuid": r["criteria__root__criteria_playlist__uuid"], "name": r["criteria__root___name"]}
            criteria = {
                "uuid": r["criteria__uuid"],
                "name": name,
                "parent": criteria_parent,
                "created_on": _datetime(r["criteria__created_on"]),
                "side": r["criteria__genre__side"],
                "wikidata_id": r["criteria__genre__wikidata_id"],
                "tree_name": r["criteria__tree_name"],
                "primary_parents": ([criteria_parent] if criteria_parent else []) + additional.get(criteria_id, []),
                "secondary_parents": secondary.get(criteria_id, []),
            }
        rows.append(
            {
                "uuid": r["uuid"],
                "name": name,
                "criteria": criteria,
                "parent": parent,
                "root": root,
                "tracks_count": r["tracks_count"],
                "views_count": r["views_count"],
                "songs_count": songs_counts[criteria_id].default_count,
                "catalogue": {
                    "genre_only_tracks_count": songs_counts[criteria_id].genre_only_tracks_count,
                    "genre_and_subgenres_tracks_count": songs_counts[criteria_id].genre_and_subgenres_tracks_count,
                },
                "is_unaccepted_root": bool(r["criteria__genre__is_unaccepted_root"]),
                "is_umbrella": bool(r["criteria__genre__is_umbrella"]),
                "scene": r["criteria__genre__scene"],
                "created_on": _datetime(r["created_on"]),
                "updated_on": _datetime(r["updated_on"]),
            }
        )
    for row in rows:
        counts = membership_counts.get(row["uuid"])
        if counts is None:
            empty_scopes = {"all": 0}
            if row["criteria"] and row["criteria"]["tree_name"] == "global":
                empty_scopes.update({"global": 0, "regional": 0})
            counts = GenreScopedCounts(0, empty_scopes)
        row["genre_only_tracks_count"] = counts.genre_only_tracks_count
        row["genre_and_subgenres_tracks_count"] = counts.genre_and_subgenres_tracks_count
        row["tracks_count"] = counts.default_count
        if artist_id is not None:
            del row["views_count"]
    if artist_id is not None:
        kept = {
            row["uuid"]
            for row in rows
            if row["catalogue"]["genre_and_subgenres_tracks_count"]["all"] > 0
            or (row["name"] == "Mainstream Pop" and row["parent"] is None)
        }
        core = {row["uuid"] for row in rows if row["uuid"] in kept and row["name"] == "Core electronic"}
        kept.update(row["uuid"] for row in rows if row["parent"] and row["parent"]["uuid"] in core)
        rows = [row for row in rows if row["uuid"] in kept]
    return rows


@extend_schema_view(
    tracks=extend_schema(
        description=TRACKS_DESCRIPTION,
        parameters=[
            OpenApiParameter("coverage", str, required=False),
            OpenApiParameter("subgenres", bool, required=False),
            OpenApiParameter("artist", OpenApiTypes.UUID, required=False),
            FROM_TRACK_PARAMETER,
        ],
        responses=TrackPlaylistRelInPageSerializer(many=True),
        filters=False,
    ),
    tree=extend_schema(
        filters=False,
        parameters=[
            OpenApiParameter("tree_name", str, required=True, enum=list(CriteriaTreeName.values)),
            OpenApiParameter("artist", OpenApiTypes.UUID, required=False),
        ],
        responses={
            200: GenrePlaylistTreeRowSerializer(many=True),
            304: None,
            400: OpenApiTypes.OBJECT,
            404: OpenApiTypes.OBJECT,
        },
    ),
)
class GenrePlaylistViewSet(CriteriaPlaylistViewSet):
    def __init__(self, **kwargs):
        super().__init__(
            model_class=GenrePlaylist,
            simple_serializer_class=GenrePlaylistSimpleSerializer,
            detailed_serializer_class=GenrePlaylistDetailedSerializer,
            **kwargs,
        )

    @action(detail=True, methods=["get"], url_path="tracks", pagination_class=PlaylistTracksPagination)
    def tracks(self, request, *args, **kwargs):
        return super().tracks(request, *args, **kwargs)

    def get_object(self):
        if self.action != "tracks" or not UUID_PATTERN.fullmatch(self.kwargs["pk"]):
            return super().get_object()
        # Scope validation needs the tree identity, loaded with the playlist rather than in
        # a separate graph query. Keep coverage parameters out of playlist identity lookup.
        playlist = get_object_or_404(self.get_queryset().select_related("criteria"), pk=self.kwargs["pk"])
        self.check_object_permissions(self.request, playlist)
        return playlist

    def _genre_selection(self, playlist, field: str) -> Q | InSubquery:
        """The requested coverage as a filter on `field`, a genre id column or alias (a bare expression, which the
        kit queryset cannot hold inside a Q)."""
        coverage = parse_coverage(self.request.query_params.get("coverage"))
        if playlist.criteria_id is None:
            if self.request.query_params.get("coverage") is not None:
                raise ValidationError({"coverage": "Genreless has no coverage selection."})
            if self.request.query_params.get("subgenres") is not None:
                raise ValidationError({"subgenres": "Genreless has no subgenres."})
            return Q(**{f"{field}__isnull": True})
        if coverage == CriteriaCoverage.ONLY:
            parse_subgenres(self.request.query_params.get("subgenres"), coverage, "global")
            return Q(**{field: playlist.criteria_id})
        scope = parse_subgenres(self.request.query_params.get("subgenres"), coverage, playlist.criteria.tree_name)
        selected = selected_genres_query(
            playlist.criteria_id, playlist.criteria.tree_name, scope, using=TrackPlaylistRel.objects.db
        )
        return InSubquery(F(field), selected)

    def get_track_playlist_rel_queryset(self, playlist):
        # The membership row carries the track's genre (`TrackPlaylistRel.genre`), so the selection filters the
        # playlist's own index range instead of probing the track table once per member.
        self._tracks_playlist = playlist
        queryset = super().get_track_playlist_rel_queryset(playlist).filter(self._genre_selection(playlist, "genre_id"))
        artist_id = self.request.query_params.get("artist")
        if artist_id is not None:
            try:
                artist_uuid = UUID(artist_id)
            except ValueError:
                raise ValidationError({"artist": "Must be an artist UUID."}) from None
            if not Artist.objects.filter(user__isnull=True, uuid=artist_uuid).exists():
                raise NotFound("Artist not found.")
            queryset = queryset.filter(track__artists=artist_uuid)
        return queryset

    def get_tracks_count(self):
        """Exact size of the `tracks/` list from the membership buckets, or None when it must be counted from rows.

        Membership is playable-only, so the list is the selected buckets minus the restricted members blocked for
        this viewer. Counting rows instead probes every member's song, which exceeds the statement timeout
        on the largest genres. `artist` and `from` narrow the list to a bounded, row-level count.
        """
        params = self.request.query_params
        if params.get("artist") is not None or params.get(FROM_QUERY_PARAM) is not None:
            return None
        playlist = self._tracks_playlist
        in_buckets = (
            GenreMembershipCount.objects.filter(playlist_id=OuterRef("pk"))
            .filter(self._genre_selection(playlist, "genre_id"))
            .values("playlist_id")
            .annotate(total=Sum("tracks_count"))
            .values("total")
        )
        blocked = (
            TrackPlaylistRel.objects.filter(playlist=OuterRef("pk"))
            .filter(self._genre_selection(playlist, "genre_id"))
            .filter(track_id__in=blocked_restricted_songs(viewer_country(self.request)).values("pk"))
            .values("playlist")
            .annotate(total=Count("pk"))
            .values("total")
        )
        # One statement, so the count costs a single query whatever the selection.
        return Playlist.objects.filter(pk=playlist.pk).values_list(
            Coalesce(Subquery(in_buckets), 0) - Coalesce(Subquery(blocked), 0), flat=True
        )[0]

    @action(detail=False, methods=["get"], url_path="tree", pagination_class=None)
    @graph_snapshot
    def tree(self, request: Request) -> HttpResponse:
        """Whole genre tree, unpaginated, cached under the DB-trigger-maintained GenreTreeVersion token."""
        tree_name = request.query_params.get(FilterFields.TREE_NAME)
        if tree_name not in CriteriaTreeName.values:
            raise ValidationError({FilterFields.TREE_NAME: f"Required, one of {CriteriaTreeName.values}"})

        artist = request.query_params.get("artist")
        if artist is not None:
            try:
                artist_id = UUID(artist)
            except ValueError:
                raise ValidationError({"artist": "Must be an artist UUID."}) from None
            if not Artist.objects.filter(user__isnull=True, uuid=artist_id).exists():
                raise NotFound("Artist not found.")
            queryset = CriteriaPlaylistFilterSet(queryset=self.get_queryset()).filter_tree_name(
                self.get_queryset(), FilterFields.TREE_NAME, tree_name
            )
            body = self.get_renderers()[0].render(_tree_rows(queryset, artist_id))
            return HttpResponse(body, content_type="application/json", headers={"Cache-Control": "no-store"})

        token = GenreTreeVersion.current_token()
        version = f"scoped-v3-{tree_name}-{settings.GIT_COMMIT}-{token}"
        etag = f'"{version}"'
        headers = {"ETag": etag, "Cache-Control": "no-cache"}
        if etag in (e.removeprefix("W/") for e in parse_etags(request.headers.get("If-None-Match", ""))):
            return HttpResponseNotModified(headers=headers)

        cache_key = f"genre-tree:{version}"
        try:
            body = cache.get(cache_key)
        except RedisError:
            logger.warning("Genre tree cache unavailable, serving uncached", exc_info=True)
            body = None
        if body is None:
            queryset = CriteriaPlaylistFilterSet(queryset=self.get_queryset()).filter_tree_name(
                self.get_queryset(), FilterFields.TREE_NAME, tree_name
            )
            body = self.get_renderers()[0].render(_tree_rows(queryset))
            try:
                cache.set(cache_key, body, TREE_CACHE_TTL)
            except RedisError:
                logger.warning("Genre tree cache unavailable, response not cached", exc_info=True)
        return HttpResponse(body, content_type="application/json", headers=headers)
