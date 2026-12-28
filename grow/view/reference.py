"""The reference's changesets and editions.

Object values are contract data: bodies are read and written with their keys as they are, without recasing.
"""

import json
from typing import Any
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.db.models import Count, QuerySet
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from jsonschema import Draft202012Validator
from rest_framework import serializers, status
from rest_framework.exceptions import ParseError, ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from the_music_tree_api_kit.view.pagination.AppPagination import AppPagination

from grow.curation.rows import bound_lock_wait
from grow.openapi.documents import component_ref
from grow.reference import service
from grow.reference.content import load_raw
from grow.reference.domains import EditionKind
from grow.reference.errors import (
    EditionConflict,
    ReferenceCode,
    ReferenceFailure,
    ReferenceInvalid,
    ReferenceRefused,
)
from grow.reference.models import Changeset, GenreEdition, ReferenceState, RegionEdition
from grow.serializer.schema.common import PAGE_PARAMETERS
from grow.serializer.schema.reference import (
    CHANGESET_CREATE_SCHEMA,
    CHANGESET_PUBLISH_SCHEMA,
    CHANGESET_UPDATE_SCHEMA,
    ChangesetDetailSerializer,
    ChangesetPageSerializer,
    EditionNumbersSerializer,
    EditionPageSerializer,
    EditionSerializer,
    PreviewSerializer,
    ReferenceErrorSerializer,
)
from grow.view.curation import CurationView
from grow.view.permission.IsCuratorOrAdmin import IsCuratorOrAdmin
from grow.view.permission.IsPipelineCuratorOrAdmin import IsPipelineCuratorOrAdmin

SCHEMA_VERSION = 1

_BAD_REQUEST = (
    ReferenceCode.UNKNOWN_OBJECT_TYPE,
    ReferenceCode.INVALID_VALUE,
    ReferenceCode.EMPTY_CHANGESET,
    ReferenceCode.UNKNOWN_BASE_EDITION,
    ReferenceCode.REFERENCE_INVALID,
)
ERROR_STATUS = {
    code: status.HTTP_400_BAD_REQUEST if code in _BAD_REQUEST else status.HTTP_409_CONFLICT for code in ReferenceCode
}
ERRORS = {status.HTTP_400_BAD_REQUEST: ReferenceErrorSerializer, status.HTTP_409_CONFLICT: ReferenceErrorSerializer}

_EDITIONS = {"regions": (EditionKind.REGION, RegionEdition), "genres": (EditionKind.GENRE, GenreEdition)}
_KIND_PARAMETER = OpenApiParameter("kind", str, OpenApiParameter.PATH, enum=list(_EDITIONS))


def _datetime(value) -> str:
    return serializers.DateTimeField().to_representation(value)


def _body(request: Request, schema: dict) -> dict:
    try:
        data = request.data
    except ParseError as error:
        raise ReferenceRefused(ReferenceCode.INVALID_VALUE, str(error.detail)) from error
    errors = sorted(Draft202012Validator(schema).iter_errors(data), key=lambda error: list(error.absolute_path))
    if errors:
        path = "/".join(str(part) for part in errors[0].absolute_path) or "<root>"
        raise ReferenceRefused(ReferenceCode.INVALID_VALUE, f"{path}: {errors[0].message}")
    return data


def _write_input(data: dict) -> dict[str, Any]:
    changes = {}
    for change in data["changes"]:
        key = (change["objectType"], change["objectId"])
        if key in changes:
            raise ReferenceRefused(ReferenceCode.INVALID_VALUE, f"changes lists {key[0]!r} {key[1]!r} twice")
        changes[key] = change["value"]
    base = data["base"]
    return {
        "reason": data["reason"],
        "changes": changes,
        "base": service.Base(region=base["regionEdition"], genre=base["genreEdition"]),
    }


def _changesets() -> QuerySet:
    return Changeset.objects.select_related(
        "author__profile", "published_by__profile", "region_edition", "genre_edition"
    )


def _changeset(uuid: UUID) -> Changeset:
    return get_object_or_404(_changesets(), pk=uuid)


def _editable(uuid: UUID) -> Changeset:
    changeset = _changeset(uuid)
    if changeset.origin == Changeset.Origin.IMPORT:
        raise ReferenceRefused(ReferenceCode.IMPORT_NOT_EDITABLE)
    return changeset


def _summary(changeset: Changeset) -> dict:
    region = getattr(changeset, "region_edition", None)
    genre = getattr(changeset, "genre_edition", None)
    return {
        "uuid": str(changeset.uuid),
        "status": changeset.status,
        "origin": changeset.origin,
        "reason": changeset.reason,
        # Never the username, which is the Google subject.
        "author": changeset.author.profile.pseudo if changeset.author else None,
        "publishedBy": changeset.published_by.profile.pseudo if changeset.published_by else None,
        "createdOn": _datetime(changeset.created_on),
        "reverts": str(changeset.reverts_id) if changeset.reverts_id else None,
        "base": {
            "regionEdition": changeset.base_region_edition_id,
            "genreEdition": changeset.base_genre_edition_id,
        },
        "regionEdition": region and region.number,
        "genreEdition": genre and genre.number,
    }


def _detail(uuid: UUID) -> dict:
    changeset = _changeset(uuid)
    revisions = list(changeset.revisions.order_by("object_type", "object_id"))
    return {
        **_summary(changeset),
        "contentSha256": service.revisions_sha256(revisions),
        "revisions": [
            {"objectType": r.object_type, "objectId": r.object_id, "before": r.before, "after": r.after}
            for r in revisions
        ],
    }


class ReferenceView(CurationView):
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]

    def handle_exception(self, exc):
        if not isinstance(exc, ReferenceFailure):
            return super().handle_exception(exc)
        body: dict[str, Any] = {"code": exc.code}
        if exc.message is not None:
            body["message"] = exc.message
        if isinstance(exc, EditionConflict):
            body["conflicts"] = [
                {
                    "objectType": c.object_type,
                    "objectId": c.object_id,
                    "base": c.base,
                    "current": c.current,
                    "proposed": c.proposed,
                }
                for c in exc.conflicts
            ]
        if isinstance(exc, ReferenceInvalid):
            body["problems"] = [
                {"code": p.code, "objectType": p.object_type, "objectId": p.object_id, "details": p.details}
                for p in exc.problems
            ]
        return Response(body, status=ERROR_STATUS[exc.code])


class ChangesetView(ReferenceView):
    permission_classes = [IsCuratorOrAdmin]


class ChangesetsView(ChangesetView):
    @extend_schema(
        operation_id="v1_reference_changesets_list",
        parameters=[OpenApiParameter("status", str, enum=Changeset.Status.values), *PAGE_PARAMETERS],
        responses=ChangesetPageSerializer,
    )
    def get(self, request: Request) -> Response:
        queryset = _changesets().annotate(revision_count=Count("revisions")).order_by("-uuid")
        if "status" in request.query_params:
            wanted = request.query_params["status"]
            if wanted not in Changeset.Status.values:
                raise ValidationError({"status": f"Must be one of {', '.join(Changeset.Status.values)}"})
            queryset = queryset.filter(status=wanted)
        paginator = AppPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(
            [{**_summary(changeset), "revisionCount": changeset.revision_count} for changeset in page]
        )

    @extend_schema(
        request={"application/json": CHANGESET_CREATE_SCHEMA},
        extensions={"x-grow-required-body": True},
        responses={status.HTTP_201_CREATED: ChangesetDetailSerializer, **ERRORS},
    )
    def post(self, request: Request) -> Response:
        data = _write_input(_body(request, CHANGESET_CREATE_SCHEMA))
        with transaction.atomic():
            bound_lock_wait(Changeset.objects.all())
            changeset = service.create_changeset(author=request.user, **data)
        return Response(_detail(changeset.uuid), status=status.HTTP_201_CREATED)


class ChangesetDetailView(ChangesetView):
    @extend_schema(responses=ChangesetDetailSerializer)
    def get(self, request: Request, uuid: UUID) -> Response:
        return Response(_detail(uuid))

    @extend_schema(
        request={"application/json": CHANGESET_UPDATE_SCHEMA},
        extensions={"x-grow-required-body": True},
        responses={status.HTTP_200_OK: ChangesetDetailSerializer, **ERRORS},
        description="Replaces the reason, changes and base of a draft still holding `contentSha256`.",
    )
    def put(self, request: Request, uuid: UUID) -> Response:
        body = _body(request, CHANGESET_UPDATE_SCHEMA)
        data = _write_input(body)
        with transaction.atomic():
            bound_lock_wait(Changeset.objects.all())
            service.update_changeset(_editable(uuid), expected_sha256=body["contentSha256"], **data)
        return Response(_detail(uuid))


class ChangesetPreviewView(ChangesetView):
    @extend_schema(responses={status.HTTP_200_OK: PreviewSerializer, **ERRORS})
    def get(self, request: Request, uuid: UUID) -> Response:
        preview = service.preview(_changeset(uuid))
        return Response(
            {
                "contentSha256": preview.content_sha256,
                "conflicts": [
                    {
                        "objectType": c.object_type,
                        "objectId": c.object_id,
                        "base": c.base,
                        "current": c.current,
                        "proposed": c.proposed,
                    }
                    for c in preview.conflicts
                ],
                "problems": [
                    {"code": p.code, "objectType": p.object_type, "objectId": p.object_id, "details": p.details}
                    for p in preview.problems
                ],
                "touched": [{"objectType": t, "objectId": i} for t, i in sorted(preview.touched)],
                "songsTouched": preview.songs_touched,
                "regionChanges": preview.region_changes,
                "genreChanges": preview.genre_changes,
            }
        )


class ChangesetPublishView(ChangesetView):
    @extend_schema(
        request={"application/json": CHANGESET_PUBLISH_SCHEMA},
        extensions={"x-grow-required-body": True},
        responses={status.HTTP_200_OK: EditionNumbersSerializer, **ERRORS},
    )
    def post(self, request: Request, uuid: UUID) -> Response:
        expected = _body(request, CHANGESET_PUBLISH_SCHEMA)["contentSha256"]
        with transaction.atomic():
            bound_lock_wait(Changeset.objects.all())
            published = service.publish(_editable(uuid), actor=request.user, expected_sha256=expected)
        return Response({"regionEdition": published.region, "genreEdition": published.genre})


class ChangesetAbandonView(ChangesetView):
    @extend_schema(request=None, responses={status.HTTP_200_OK: ChangesetDetailSerializer, **ERRORS})
    def post(self, request: Request, uuid: UUID) -> Response:
        with transaction.atomic():
            bound_lock_wait(Changeset.objects.all())
            service.abandon(_editable(uuid))
        return Response(_detail(uuid))


class ChangesetRevertView(ChangesetView):
    @extend_schema(request=None, responses={status.HTTP_201_CREATED: ChangesetDetailSerializer, **ERRORS})
    def post(self, request: Request, uuid: UUID) -> Response:
        with transaction.atomic():
            bound_lock_wait(Changeset.objects.all())
            revert = service.revert(_changeset(uuid), actor=request.user)
        return Response(_detail(revert.uuid), status=status.HTTP_201_CREATED)


class ChangesetExportView(ChangesetView):
    @extend_schema(responses={status.HTTP_200_OK: component_ref("ReferenceChangeset")})
    def get(self, request: Request, uuid: UUID) -> Response:
        return Response({"schemaVersion": SCHEMA_VERSION, "environment": settings.GROW_ENVIRONMENT, **_detail(uuid)})


class EditionView(ReferenceView):
    permission_classes = [IsPipelineCuratorOrAdmin]

    @staticmethod
    def editions(kind: str) -> tuple[EditionKind, QuerySet]:
        if kind not in _EDITIONS:
            raise Http404
        edition_kind, model = _EDITIONS[kind]
        related = ["content", "region_edition"] if edition_kind is EditionKind.GENRE else ["content"]
        return edition_kind, model.objects.select_related(*related)


def _metadata(kind: EditionKind, edition) -> dict:
    region = edition.region_edition if kind is EditionKind.GENRE else None
    return {
        "kind": kind,
        "number": edition.number,
        "sha256": edition.content_id,
        "rulesVersion": edition.rules_version,
        "publishedOn": _datetime(edition.published_on),
        "changeset": str(edition.changeset_id),
        "regionEdition": region and {"number": region.number, "sha256": region.content_id},
        "licenses": edition.licenses,
    }


def _current_number(kind: EditionKind) -> int | None:
    state = ReferenceState.objects.get(pk=1)
    return state.current_region_id if kind is EditionKind.REGION else state.current_genre_id


def _with_status(kind: EditionKind, edition, current: int | None) -> dict:
    return {**_metadata(kind, edition), "size": edition.content.size, "isCurrent": edition.number == current}


class EditionsView(EditionView):
    @extend_schema(
        operation_id="v1_reference_editions_list",
        parameters=[_KIND_PARAMETER, *PAGE_PARAMETERS],
        responses=EditionPageSerializer,
    )
    def get(self, request: Request, kind: str) -> Response:
        edition_kind, queryset = self.editions(kind)
        paginator = AppPagination()
        page = paginator.paginate_queryset(queryset.defer("content__body").order_by("-number"), request, view=self)
        current = _current_number(edition_kind)
        return paginator.get_paginated_response([_with_status(edition_kind, edition, current) for edition in page])


class EditionDetailView(EditionView):
    @extend_schema(parameters=[_KIND_PARAMETER], responses=EditionSerializer)
    def get(self, request: Request, kind: str, number: int) -> Response:
        edition_kind, queryset = self.editions(kind)
        edition = get_object_or_404(queryset.defer("content__body"), number=number)
        return Response(_with_status(edition_kind, edition, _current_number(edition_kind)))


class EditionExportView(EditionView):
    @extend_schema(parameters=[_KIND_PARAMETER], responses={status.HTTP_200_OK: component_ref("ReferenceEdition")})
    def get(self, request: Request, kind: str, number: int) -> HttpResponse:
        edition_kind, queryset = self.editions(kind)
        edition = get_object_or_404(queryset, number=number)
        head = {
            "schemaVersion": SCHEMA_VERSION,
            "environment": settings.GROW_ENVIRONMENT,
            **_metadata(edition_kind, edition),
        }
        # The stored canonical bytes are inserted as they are: parsing and rendering them would cost their size again.
        # They are checked against their sha256 before the first byte of the response.
        content = load_raw(edition)
        document = json.dumps(head, ensure_ascii=False).encode()[:-1] + b',"content":' + content + b"}"
        return HttpResponse(document, content_type="application/json")
