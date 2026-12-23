import json
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.db import transaction
from django.http import QueryDict
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from the_music_tree_genre_graph import GraphValidationError
from the_music_tree_genre_kit.genre_graph.storage import GraphRevisionConflict
from the_music_tree_genre_kit.playlist.Playlist import Playlist

from grow.artist_selection_counts.reader import projected_artist_exact_counts
from grow.bulk_import.analyze import analyze
from grow.bulk_import.BulkImportRun import GENRE_GRAPH_KIND, BulkImportRun
from grow.bulk_import.lifecycle import accept_attempt
from grow.genre_graph.bulk_import.merge import merge_reference_graph_import_run
from grow.genre_graph.selection import require_reference_graph
from grow.genre_graph.service import reference_dataset
from grow.genre_graph.snapshot import graph_snapshot
from grow.genre_graph.song_selection import (
    exact_song_counts,
    genre_selection_nodes,
    genre_tree,
    grouped_rollup,
    parse_genre,
    select_genre_songs,
    song_counts,
)
from grow.genre_selection_counts.reader import projected_exact_counts, projected_selection_counts
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.Criteria import Criteria
from grow.model.criteria.GenreTmtIdRedirect import GenreTmtIdRedirect
from grow.model.curation.CurationSyncState import CurationSyncState
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.import_run.ImportRun import ImportRun
from grow.model.playlist.children.criteria.CriteriaPlaylist import CriteriaPlaylist
from grow.model.playlist.GenreCatalogueCount import GenreCatalogueCount
from grow.model.song.Song import Song
from grow.model.song.SongCurationManager import SongCurationManager
from grow.openapi.documents import component_ref, object_schema
from grow.pipeline_run.link import HEADER_PARAMETER, linked_pipeline_run
from grow.search.cache import SearchCache, cached_search
from grow.serializer.model.criteria.children.genre.input.alias_of import GenreAliasOfSerializer
from grow.serializer.model.criteria.children.genre.input.exclude import GenreExcludeSerializer
from grow.serializer.model.criteria.children.genre.input.merge_overview import GenreMergeOverviewSerializer
from grow.serializer.model.criteria.children.genre.input.name_conflict_validate import (
    GenreNameConflictValidateSerializer,
)
from grow.serializer.model.criteria.children.genre.input.post import GenrePostSerializer
from grow.serializer.model.criteria.children.genre.input.put import GenrePutSerializer
from grow.serializer.model.criteria.children.genre.input.unaccepted_root_accept import (
    GenreUnacceptedRootAcceptSerializer,
)
from grow.serializer.model.criteria.children.genre.output.detailed import GenreDetailedSerializer
from grow.serializer.model.criteria.children.genre.output.name_conflict_group import GenreNameConflictGroupSerializer
from grow.serializer.model.criteria.children.genre.output.simple import GenreSimpleSerializer
from grow.serializer.model.criteria.children.genre.search import GenreSearchQuerySerializer, GenreSearchResultSerializer
from grow.serializer.model.criteria.output.overview import CriteriaOverviewSerializer
from grow.serializer.model.song.output.without_playlists import SongWithoutPlaylistsSerializer
from grow.serializer.schema.common import PAGE_PARAMETERS, DetailSerializer, TaskIdSerializer, paginated_serializer
from grow.serializer.schema.genre import (
    GenreAliasConflictSerializer,
    GenreAliasCountsSerializer,
    GenreLinkSuggestionSerializer,
    GenreOverviewMergeCountsSerializer,
)
from grow.serializer.schema.genre_selection import (
    GroupedSelectionCountSerializer,
    GroupedSelectionQuery,
    SelectionCountSerializer,
    SelectionScopeQuery,
    SelectionTreeSerializer,
)
from grow.view.grouped_selection_counts_renderer import GroupedSelectionCountsRenderer
from grow.view.permission.IsAdmin import IsAdmin
from grow.view.permission.IsPipelineOrAdmin import IsPipelineOrAdmin
from grow.view.viewset.mixin.BulkImportRunMixin import enqueue_merge, import_run_status_action
from grow.view.viewset.model.criteria.CriteriaViewSet import CriteriaViewSet
from grow.view.viewset.model.HistoryActionMixin import HistoryActionMixin
from grow.workload.queue import without_durable_work
from grow.youtube_regions import viewer_country

# Bump when the search payload shape changes: the tree version token only moves on genre writes, so results cached
# in the old shape would otherwise be served until the next write or TTL.
GENRE_SEARCH_PAYLOAD_VERSION = 3


@extend_schema_view(
    destroy=extend_schema(
        responses={
            status.HTTP_204_NO_CONTENT: None,
            status.HTTP_400_BAD_REQUEST: OpenApiResponse(
                description="The genre is bound to the reference graph, is a required root or absorbed another genre "
                "(api-kit error envelope)."
            ),
        }
    ),
    update=extend_schema(request=GenrePutSerializer),
    overview=extend_schema(responses=CriteriaOverviewSerializer),
    search=extend_schema(
        parameters=[GenreSearchQuerySerializer], responses=GenreSearchResultSerializer(many=True), filters=False
    ),
    exclude=extend_schema(request=GenreExcludeSerializer, responses=GenreDetailedSerializer),
    name_conflicts=extend_schema(responses=GenreNameConflictGroupSerializer(many=True), filters=False),
    validate_name_conflicts=extend_schema(
        request=GenreNameConflictValidateSerializer, responses={status.HTTP_204_NO_CONTENT: None}
    ),
    unaccepted_roots=extend_schema(responses=GenreSimpleSerializer(many=True), filters=False),
    accept_unaccepted_roots=extend_schema(
        request=GenreUnacceptedRootAcceptSerializer, responses={status.HTTP_204_NO_CONTENT: None}
    ),
    link_suggestions=extend_schema(responses=GenreLinkSuggestionSerializer(many=True), filters=False),
    alias_of=extend_schema(
        request=GenreAliasOfSerializer,
        responses={
            status.HTTP_200_OK: GenreDetailedSerializer,
            status.HTTP_400_BAD_REQUEST: GenreAliasConflictSerializer,
            status.HTTP_409_CONFLICT: DetailSerializer,
        },
    ),
    alias_of_preview=extend_schema(parameters=[GenreAliasOfSerializer], responses=GenreAliasCountsSerializer),
    merge_overview=extend_schema(
        request=GenreMergeOverviewSerializer,
        responses={
            status.HTTP_200_OK: GenreDetailedSerializer,
            status.HTTP_400_BAD_REQUEST: GenreAliasConflictSerializer,
            status.HTTP_409_CONFLICT: DetailSerializer,
        },
    ),
    merge_overview_preview=extend_schema(
        parameters=[GenreMergeOverviewSerializer], responses=GenreOverviewMergeCountsSerializer
    ),
    by_tmt_id=extend_schema(
        parameters=[OpenApiParameter("tmt_id", str, OpenApiParameter.PATH)], responses=GenreDetailedSerializer
    ),
)
class GenreViewSet(HistoryActionMixin, CriteriaViewSet):
    http_method_names = [method for method in CriteriaViewSet.http_method_names if method != "patch"]
    throttle_scope = "genre-search"

    list = graph_snapshot(CriteriaViewSet.list)
    retrieve = graph_snapshot(CriteriaViewSet.retrieve)

    # Replaces the kit's parent-only tree, which CriteriaViewSet still answers with 405 for tags.
    @extend_schema(responses=SelectionTreeSerializer, filters=False)
    @action(detail=False, methods=["get"], url_path="tree", pagination_class=None)
    @graph_snapshot
    def tree(self, request):
        """Published genre tree: one node per genre UUID, with its display parent, and every parent edge."""
        require_reference_graph()
        return Response(genre_tree(reference_dataset().revision))

    @extend_schema(
        parameters=[SelectionScopeQuery],
        responses={
            status.HTTP_200_OK: SelectionCountSerializer,
            status.HTTP_503_SERVICE_UNAVAILABLE: OpenApiResponse(
                description="Without artist, the genre selection count projection is not built, not ready or stale "
                "(api-kit error envelope, code genre_selection_counts_unavailable). Requests with artist are not affected."
            ),
        },
        filters=False,
    )
    @action(detail=False, methods=["get"], url_path="selection-counts")
    @graph_snapshot
    def selection_counts(self, request):
        query, dataset = self._selection_count_query(request, SelectionScopeQuery)
        genre = parse_genre(query["genre"])
        coverage, subgenres = query.get("coverage"), query.get("subgenres")
        artist = query.get("artist")
        country = viewer_country(request)
        if artist is None:
            nodes = genre_selection_nodes(genre=genre, coverage=coverage, subgenres=subgenres)
            catalogue_count, playable_count = projected_selection_counts(node_ids=nodes, country=country)
            counts = {"catalogue_count": catalogue_count, "playable_count": playable_count}
        else:
            selected = select_genre_songs(
                self._selection_count_songs(artist), genre=genre, coverage=coverage, subgenres=subgenres
            )
            counts = song_counts(selected, country)
        return self._selection_count_response({"genre_id": genre, **counts}, country, dataset)

    @extend_schema(
        parameters=[GroupedSelectionQuery],
        responses={
            status.HTTP_200_OK: GroupedSelectionCountSerializer,
            status.HTTP_503_SERVICE_UNAVAILABLE: OpenApiResponse(
                description="The genre selection count projection is not built, not ready or stale (api-kit error "
                "envelope, code genre_selection_counts_unavailable). Requests with artist are not affected."
            ),
        },
        filters=False,
    )
    @action(
        detail=False,
        methods=["get"],
        url_path="selection-counts/grouped",
        renderer_classes=[GroupedSelectionCountsRenderer],
    )
    @graph_snapshot
    def grouped_selection_counts(self, request):
        query, dataset = self._selection_count_query(request, GroupedSelectionQuery)
        country = viewer_country(request)
        artist = query.get("artist")
        if artist is None:
            exact = projected_exact_counts(country=country)
        else:
            # The artist's buckets are exact when current; otherwise the same counts come from its songs.
            exact = projected_artist_exact_counts(artist_id=artist, country=country)
            if exact is None:
                exact = exact_song_counts(self._selection_count_songs(artist), country)
        counts = grouped_rollup(exact)
        return self._selection_count_response({"results": counts}, country, dataset)

    @staticmethod
    def _selection_count_query(request, serializer):
        query = serializer(data=request.query_params)
        if set(request.query_params) - query.fields.keys():
            raise ValidationError({"detail": "Unknown selection count parameter."})
        query.is_valid(raise_exception=True)
        return query.validated_data, require_reference_graph()

    @staticmethod
    def _selection_count_songs(artist):
        songs = Song.objects.all()
        return songs if artist is None else songs.filter(artists=artist)

    @staticmethod
    def _selection_count_response(data, country, dataset):
        return Response(
            data,
            headers={
                "Cache-Control": "private, no-store",
                "X-Playback-Country": country or "unknown",
                "X-Genre-Graph-Revision": str(dataset.revision),
                "X-Genre-Membership-Revision": str(dataset.membership_revision),
            },
        )

    overview = graph_snapshot(CriteriaViewSet.overview)

    def get_queryset(self):
        return super().get_queryset().exclude(genre_graph_id__isnull=False, graph_node__is_active=False)

    def __init__(self, **kwargs):
        from grow.filtering.set.criteria.children.genre.GenreFilterSet import GenreFilterSet

        super().__init__(
            model_class=Genre,
            simple_serializer_class=GenreSimpleSerializer,
            detailed_serializer_class=GenreDetailedSerializer,
            filterset_class=GenreFilterSet,
            create_serializer_class=GenrePostSerializer,
            update_serializer_class=GenrePutSerializer,
            **kwargs,
        )

    @action(
        detail=False,
        methods=["get"],
        authentication_classes=[],
        permission_classes=[AllowAny],
        throttle_classes=[ScopedRateThrottle],
        pagination_class=None,
    )
    @graph_snapshot
    def search(self, request: Request) -> Response:
        query = GenreSearchQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        q, limit, tree_name = (query.validated_data[k] for k in ("q", "limit", "tree_name"))
        # The tree version token is regenerated by DB triggers on every genre or playlist write, so a key built
        # on it can't serve results from before an import, curation, or admin edit.
        payload = cached_search(
            SearchCache.GENRES,
            q,
            (GENRE_SEARCH_PAYLOAD_VERSION, limit, tree_name, GenreTreeVersion.current_token()),
            lambda: GenreSearchResultSerializer(Genre.objects.search(q, limit, tree_name), many=True).data,
        )
        return Response(payload)

    @action(detail=False, methods=["get"], url_path=r"by-tmt-id/(?P<tmt_id>[^/.]+)", pagination_class=None)
    @graph_snapshot
    def by_tmt_id(self, request: Request, tmt_id: str) -> Response:
        # A released id is kept by the redirect of the genre that absorbed its holder, so stored keys keep resolving.
        queryset = self.get_queryset()
        genre = queryset.filter(tmt_id=tmt_id).first()
        if genre is None:
            redirect = get_object_or_404(GenreTmtIdRedirect.objects.all(), tmt_id=tmt_id)
            genre = get_object_or_404(queryset, pk=redirect.genre_id)
        return self._detailed(genre)

    graph_import_run_status = import_run_status_action(
        "graph/", GENRE_GRAPH_KIND, merge_reference_graph_import_run, name="graph_import_run_status"
    )

    @action(detail=True, methods=["post"])
    def exclude(self, request: Request, *args, **kwargs) -> Response:
        genre = self.get_object()
        input_serializer = GenreExcludeSerializer(data=request.data)
        input_serializer.is_valid(raise_exception=True)
        instance = Genre.objects.exclude_instance(
            genre, input_serializer.validated_data["category"], **self._get_manager_write_kwargs(request)
        )
        return self._detailed(instance)

    @action(detail=False, methods=["get"], url_path="name-conflicts", pagination_class=None)
    def name_conflicts(self, request: Request) -> Response:
        groups = Genre.objects.get_name_conflict_groups()
        return Response(data=GenreNameConflictGroupSerializer(groups, many=True).data)

    @action(detail=False, methods=["post"], url_path="name-conflicts/validate")
    def validate_name_conflicts(self, request: Request) -> Response:
        serializer = GenreNameConflictValidateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        Genre.objects.validate_name_conflict_group(
            {genre["uuid"]: genre["name"] for genre in serializer.validated_data["genres"]},
            **self._get_manager_write_kwargs(request),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["get"], url_path="unaccepted-roots", pagination_class=None)
    def unaccepted_roots(self, request: Request) -> Response:
        genres = Genre.objects.get_unaccepted_roots()
        return Response(data=GenreSimpleSerializer(genres, many=True).data)

    @action(detail=False, methods=["post"], url_path="unaccepted-roots/accept")
    def accept_unaccepted_roots(self, request: Request) -> Response:
        serializer = GenreUnacceptedRootAcceptSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        Genre.objects.accept_roots(
            [genre["uuid"] for genre in serializer.validated_data["genres"]],
            **self._get_manager_write_kwargs(request),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _genre_by_uuid(self, uuid) -> Genre:
        return get_object_or_404(self.get_queryset(), uuid=uuid)

    def _detailed(self, genre: Genre) -> Response:
        return Response(data=self._get_detailed_serializer(genre).data)

    @action(
        detail=True, methods=["get"], url_path="link-suggestions", permission_classes=[IsAdmin], pagination_class=None
    )
    def link_suggestions(self, request: Request, *args, **kwargs) -> Response:
        songs = SongCurationManager.link_suggestions(self.get_object())
        data = SongWithoutPlaylistsSerializer(songs, many=True, context=self.get_serializer_context()).data
        return Response(
            [{**item, "shared_artists": song.shared_artists} for item, song in zip(data, songs, strict=True)]
        )

    @action(detail=True, methods=["post"], url_path="alias-of", permission_classes=[IsAdmin])
    def alias_of(self, request: Request, *args, **kwargs) -> Response:
        serializer = GenreAliasOfSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            target = Genre.objects.alias_instance(
                self.get_object(),
                self._genre_by_uuid(serializer.validated_data["target"]),
                **self._get_manager_write_kwargs(request),
            )
        except GraphRevisionConflict as error:
            return Response({"detail": str(error)}, status=status.HTTP_409_CONFLICT)
        except GraphValidationError as error:
            return Response(
                {"detail": str(error), "paths": [list(path) for path in getattr(error, "paths", [])]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return self._detailed(target)

    @action(detail=True, methods=["get"], url_path="alias-of/preview", permission_classes=[IsAdmin])
    def alias_of_preview(self, request: Request, *args, **kwargs) -> Response:
        serializer = GenreAliasOfSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        counts = Genre.objects.alias_counts(self.get_object(), self._genre_by_uuid(serializer.validated_data["target"]))
        return Response(counts)

    @action(detail=True, methods=["post"], url_path="merge-overview", permission_classes=[IsAdmin])
    def merge_overview(self, request: Request, *args, **kwargs) -> Response:
        serializer = GenreMergeOverviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            target = Genre.objects.merge_overview_instance(
                self.get_object(),
                self._genre_by_uuid(serializer.validated_data["target"]),
                **self._get_manager_write_kwargs(request),
            )
        except GraphRevisionConflict as error:
            return Response({"detail": str(error)}, status=status.HTTP_409_CONFLICT)
        except GraphValidationError as error:
            return Response(
                {"detail": str(error), "paths": [list(path) for path in getattr(error, "paths", [])]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return self._detailed(target)

    @action(detail=True, methods=["get"], url_path="merge-overview/preview", permission_classes=[IsAdmin])
    def merge_overview_preview(self, request: Request, *args, **kwargs) -> Response:
        serializer = GenreMergeOverviewSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        counts = Genre.objects.overview_merge_counts(
            self.get_object(), self._genre_by_uuid(serializer.validated_data["target"])
        )
        return Response(counts)
