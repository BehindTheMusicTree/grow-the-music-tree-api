import gc
from datetime import timedelta

from django.conf import settings
from django.db import connection, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView
from the_music_tree_genre_graph import GenreGraph, GraphValidationError
from the_music_tree_genre_kit.genre_graph.assignments import assignment_snapshot
from the_music_tree_genre_kit.genre_graph.models import (
    GenreGraphAssignmentState,
    GenreGraphAttributionRevision,
)
from the_music_tree_genre_kit.genre_graph.storage import (
    GraphRevisionConflict,
    current_payload,
    effective_attributions,
    graph_read_transaction,
    tracks_needing_refinement,
)

from grow.authentication.ApiKeyAuthentication import ApiKeyAuthentication
from grow.authentication.GoogleIdTokenAuthentication import GoogleIdTokenAuthentication
from grow.bulk_import.BulkImportRun import GENRE_GRAPH_KIND, BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt, ImportReceipt
from grow.bulk_import.lifecycle import accept_attempt
from grow.genre_graph.bulk_import.GenreGraphImportPayload import GenreGraphImportPayload
from grow.genre_graph.bulk_import.merge import merge_reference_graph_import_run
from grow.genre_graph.roots import root_contract
from grow.genre_graph.service import (
    DATASET_KEY,
    import_reference_graph,
    reference_dataset,
    reference_graph_import_is_stale,
    reference_graph_revision,
    restore_reference_graph,
    restore_song_attributions,
    write_song_attributions,
)
from grow.model.song.Song import Song
from grow.pipeline_run.link import HEADER_PARAMETER, linked_pipeline_run
from grow.serializer.schema.common import DetailSerializer, TaskIdSerializer
from grow.serializer.schema.genre_graph import (
    AttributionsField,
    GenreGraphField,
    GraphAssignmentTokensSerializer,
    GraphProvenanceField,
    GraphRevisionSerializer,
    GraphTokensSerializer,
    ReferenceGraphRootsSerializer,
    ReferenceGraphSerializer,
    RetirementsField,
    SongAttributionsSerializer,
)
from grow.view.permission.IsCuratorOrAdmin import IsCuratorOrAdmin
from grow.view.permission.IsPipelineOrAdmin import IsPipelineOrAdmin
from grow.view.viewset.mixin.BulkImportRunMixin import enqueue_merge
from grow.workload.queue import without_durable_work


class GraphInput(serializers.Serializer):
    def get_fields(self):
        fields = super().get_fields()
        for name, public_name in (
            ("expected_revision", "expectedRevision"),
            ("expected_assignment_revision", "expectedAssignmentRevision"),
            ("expected_membership_revision", "expectedMembershipRevision"),
        ):
            if name in fields:
                field = fields.pop(name)
                field.source = name
                fields[public_name] = field
        return fields


class GraphImportInput(GraphInput):
    graph = GenreGraphField()
    mapping = serializers.DictField(child=serializers.UUIDField(allow_null=True))
    expected_revision = serializers.UUIDField(allow_null=True)
    retirements = RetirementsField(child=serializers.DictField(), required=False)


class GraphRestoreInput(GraphInput):
    revision = serializers.UUIDField()
    expected_revision = serializers.UUIDField()
    retirements = RetirementsField(child=serializers.DictField(), required=False)


class AttributionInput(GraphInput):
    attributions = AttributionsField(child=serializers.ListField(child=serializers.DictField(), allow_empty=False))
    expected_assignment_revision = serializers.UUIDField(allow_null=True)
    expected_revision = serializers.UUIDField()
    expected_membership_revision = serializers.UUIDField()


class AttributionRestoreInput(GraphInput):
    expected_assignment_revision = serializers.UUIDField(allow_null=True)
    revision = serializers.UUIDField()
    expected_revision = serializers.UUIDField()
    expected_membership_revision = serializers.UUIDField()


def _assignment_token(dataset, song_id):
    revision = (
        GenreGraphAssignmentState.objects.filter(dataset=dataset, track_id=song_id)
        .values_list("revision", flat=True)
        .first()
    )
    return {"assignmentRevision": str(revision) if revision is not None else None}


def _tokens(dataset):
    return {"revision": str(dataset.revision), "membershipRevision": str(dataset.membership_revision)}


class GraphView(APIView):
    authentication_classes = [GoogleIdTokenAuthentication, ApiKeyAuthentication]
    # Semantic identities and provenance keys are opaque contract data.
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]

    def handle_exception(self, exc):
        if isinstance(exc, GraphRevisionConflict):
            return Response({"detail": str(exc)}, status=409)
        if isinstance(exc, GraphValidationError):
            return Response({"detail": str(exc)}, status=400)
        return super().handle_exception(exc)


# Base of the views that load a whole graph payload. A comment: drf-spectacular would publish a docstring.
class WholeGraphView(GraphView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        # DRF request/response cycles keep the previous request's payload alive until a full collection.
        gc.collect()


class ReferenceGraphView(WholeGraphView):
    def get_permissions(self):
        return [AllowAny()] if self.request.method == "GET" else [IsPipelineOrAdmin()]

    @extend_schema(responses=ReferenceGraphSerializer)
    def get(self, request):
        reference_dataset()
        with graph_read_transaction(key=DATASET_KEY) as dataset:
            mapping = dict(dataset.nodes.filter(is_active=True).values_list("identity", "grow_criteria__pk"))
            if any(pk is None for pk in mapping.values()):
                raise GraphValidationError("Reference graph contains unbound identities")
            return Response(
                {
                    **_tokens(dataset),
                    "graph": current_payload(dataset),
                    "mapping": {key: str(pk) for key, pk in mapping.items()},
                }
            )

    @extend_schema(request=GraphImportInput, responses=GraphTokensSerializer)
    @transaction.atomic
    def put(self, request):
        serializer = GraphImportInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        dataset = import_reference_graph(
            payload=data["graph"],
            mapping=data["mapping"],
            expected_revision=data["expected_revision"],
            curation_exported_on=data["graph"].get("curationExportedOn"),
            retirements=data.get("retirements"),
        )
        return Response(_tokens(dataset))


class ReferenceGraphRevisionView(GraphView):
    permission_classes = [AllowAny]

    @extend_schema(responses=GraphRevisionSerializer)
    def get(self, request):
        revision = reference_graph_revision()
        return Response(
            {"revision": str(revision) if revision is not None else None}, headers={"Cache-Control": "no-store"}
        )


class ReferenceGraphRootsView(WholeGraphView):
    permission_classes = [AllowAny]

    @extend_schema(
        responses={status.HTTP_200_OK: ReferenceGraphRootsSerializer, status.HTTP_400_BAD_REQUEST: DetailSerializer}
    )
    def get(self, request):
        reference_dataset()
        with graph_read_transaction(key=DATASET_KEY) as dataset:
            return Response(root_contract(dataset), headers={"Cache-Control": "no-store"})


class ReferenceGraphImportRunsView(WholeGraphView):
    """
    Queues a reference graph import (same body as `PUT genres/graph/`) and answers 202 `{taskId}`; the merge runs in the
    worker, so the initial cutover over every song is not bound by the web `statement_timeout`. The checks here only
    fail fast: the worker repeats them under its locks.
    """

    permission_classes = [IsPipelineOrAdmin]

    @extend_schema(
        request=GraphImportInput,
        parameters=[HEADER_PARAMETER],
        responses={status.HTTP_202_ACCEPTED: TaskIdSerializer, status.HTTP_409_CONFLICT: DetailSerializer},
    )
    def post(self, request):
        serializer = GraphImportInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        GenreGraph(data["graph"])
        expected = data["expected_revision"]
        if reference_graph_import_is_stale(
            payload=data["graph"], expected_revision=expected, retirements=data.get("retirements")
        ):
            raise GraphRevisionConflict("Reference graph revision changed; reload before importing")
        actor_id = None if request.auth.role == "pipeline" else request.user.pk
        pipeline_run = linked_pipeline_run(request)
        body = {
            "graph": data["graph"],
            "mapping": {key: str(value) if value is not None else None for key, value in data["mapping"].items()},
            "expected_revision": str(expected) if expected is not None else None,
            "retirements": data.get("retirements"),
        }
        with transaction.atomic():
            # Serialize concurrent POSTs: the exists() check below takes no row lock.
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [GENRE_GRAPH_KIND])
            if settings.GROW_BACKGROUND_BACKEND == "legacy":
                stale = without_durable_work(
                    BulkImportRun.objects.filter(
                        kind=GENRE_GRAPH_KIND,
                        committed_on__lt=timezone.now() - timedelta(seconds=2 * settings.Q_CLUSTER["timeout"]),
                    )
                )
                GenreGraphImportPayload.objects.filter(run_id__in=stale.values("pk")).delete()
                stale.delete()
            existing = BulkImportRun.objects.filter(kind=GENRE_GRAPH_KIND).first()
            if existing is not None:
                detail = "A graph import is already running"
                if settings.GROW_BACKGROUND_BACKEND == "postgres":
                    last = ImportAttempt.objects.filter(run_id=existing.pk).order_by("-attempt").first()
                    if last is not None and last.state == ImportAttempt.State.FAILED:
                        if ImportReceipt.objects.filter(pk=existing.pk).exists():
                            detail = (
                                "The previous graph import applied its data but still needs cleanup; see worker logs"
                            )
                        else:
                            detail = f"Previous graph import {existing.pk} failed with staging retained; see discard_failed_import"
                return Response({"detail": detail}, status=status.HTTP_409_CONFLICT)
            run = BulkImportRun.objects.create(
                kind=GENRE_GRAPH_KIND,
                committed_on=timezone.now(),
                actor_id=actor_id,
                record=request.auth.role == "pipeline",
                pipeline_run_request=pipeline_run,
            )
            GenreGraphImportPayload.objects.create(run_id=run.pk, payload=body)
            attempt = accept_attempt(run)
        if settings.GROW_BACKGROUND_BACKEND == "legacy":
            enqueue_merge(merge_reference_graph_import_run, run, attempt)
        return Response({"taskId": attempt.task_id}, status=status.HTTP_202_ACCEPTED)


class ReferenceGraphRestoreView(WholeGraphView):
    permission_classes = [IsCuratorOrAdmin]

    @extend_schema(request=GraphRestoreInput, responses=GraphTokensSerializer)
    def post(self, request):
        serializer = GraphRestoreInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(_tokens(restore_reference_graph(**serializer.validated_data)))


class SongAttributionsView(GraphView):
    def get_permissions(self):
        return [AllowAny()] if self.request.method == "GET" else [IsCuratorOrAdmin()]

    @extend_schema(responses=SongAttributionsSerializer)
    def get(self, request, song_id):
        reference_dataset()
        with graph_read_transaction(key=DATASET_KEY) as dataset:
            song = get_object_or_404(Song, pk=song_id)
            direct = assignment_snapshot(dataset=dataset, track_id=song.pk)
            effective = list(
                effective_attributions(key=DATASET_KEY)
                .filter(track_id=song_id)
                .order_by("node__identity")
                .values_list("node__identity", flat=True)
            )
            return Response(
                {
                    **_tokens(dataset),
                    "attributions": direct,
                    **_assignment_token(dataset, song_id),
                    "effectiveAttributions": effective,
                    "needsRefinement": tracks_needing_refinement(
                        Song.objects.filter(pk=song_id), key=DATASET_KEY
                    ).exists(),
                }
            )

    @extend_schema(request=AttributionInput, responses=GraphAssignmentTokensSerializer)
    @transaction.atomic
    def put(self, request, song_id):
        get_object_or_404(Song, pk=song_id)
        reference_dataset()
        serializer = AttributionInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        dataset = write_song_attributions(song_id=song_id, **serializer.validated_data)
        return Response({**_tokens(dataset), **_assignment_token(dataset, song_id)})


class SongAttributionsRestoreView(GraphView):
    permission_classes = [IsCuratorOrAdmin]

    @extend_schema(request=AttributionRestoreInput, responses=GraphAssignmentTokensSerializer)
    @transaction.atomic
    def post(self, request, song_id):
        get_object_or_404(Song, pk=song_id)
        reference_dataset()
        serializer = AttributionRestoreInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        get_object_or_404(
            GenreGraphAttributionRevision, dataset_id=DATASET_KEY, track_id=song_id, revision=data["revision"]
        )
        dataset = restore_song_attributions(song_id=song_id, **data)
        return Response({**_tokens(dataset), **_assignment_token(dataset, song_id)})
