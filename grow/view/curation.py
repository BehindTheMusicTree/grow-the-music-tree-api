import re
import uuid
from dataclasses import asdict
from datetime import UTC
from typing import Any

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Count, Q, TextField
from django.db.models.functions import Cast, Coalesce
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from the_music_tree_api_kit.view.pagination.AppPagination import AppPagination
from the_music_tree_grow_contracts.curation_lists import (
    ADDITION_LISTS,
    CURATION_LISTS,
    GENRE_ALIAS_LIST,
    IDENTITY_PLACES_LIST,
    ITEM_ID_COLUMNS,
    ITEM_ID_PATTERN,
    KEY_MAX_LENGTH,
)

from grow.authentication.ApiKeyAuthentication import ApiKeyAuthentication
from grow.authentication.GoogleIdTokenAuthentication import GoogleIdTokenAuthentication
from grow.curation.edges import RULE_ITEM_COLUMNS, edge_rules, find_edge_rules
from grow.curation.essential_songs import LIST_NAME as ESSENTIAL_SONGS_LIST
from grow.curation.essential_songs import apply_essential_songs
from grow.curation.export_snapshot import curation_export_body
from grow.curation.genre_aliases import prepare_alias_write, search_alias_targets
from grow.curation.history import FORMER_LIST_NAMES, HISTORY_ITEM_ID_COLUMNS
from grow.curation.identity_registry import find_identity_reference_errors, find_identity_registry_write_error
from grow.curation.labels import item_ids, resolve_item_labels, snapshot_item_ids
from grow.curation.local_genres import (
    GENERATED_OVERVIEW_PREFIX,
    find_local_genre_removal_error,
    stored_entry_keys,
)
from grow.curation.origin_places import (
    ADDITIONS_LIST,
    find_origin_place_errors,
    origin_place_check,
    report_origin_places,
)
from grow.curation.origin_places import LIST_NAME as ORIGINS_LIST
from grow.curation.place_alerts import COMBINED_GENRE_TARGETS_LIST, report_place_conflicts
from grow.curation.place_anchoring import LIST_NAME as PLACE_ANCHORINGS_LIST
from grow.curation.place_anchoring import (
    item_resolution_payload,
    report_place_anchors,
)
from grow.curation.place_graph import load_place_graph
from grow.curation.place_ids import (
    PLACE_LISTS,
    find_duplicate_place,
    place_of,
    resolve_places,
    unresolved_error,
)
from grow.curation.resolutions import apply_wikidata_resolutions
from grow.curation.rows import (
    FROZEN_LISTS,
    KEY_SEPARATOR,
    InvalidRow,
    ParsedRow,
    RowConflict,
    bound_lock_wait,
    check_edit,
    find_graph_removal_error,
    find_item_rules,
    find_manual_overview_errors,
    lock_writes,
)
from grow.curation.rule_set import MERGE_LIST, Violation, find_stored_violations
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.children.genre.GenreManager import PendingGenreInUse, PendingGenreNotFound
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationExport import CurationExport
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.curation.CurationSyncState import CurationSyncState
from grow.model.curation.GenreEdgeRule import DECISION_ID_MAX_LENGTH, GenreEdgeRule
from grow.model.curation.WikidataItem import WikidataItem
from grow.model.history.HistoryEntry import HistoryEntry
from grow.openapi.documents import component_ref, object_schema
from grow.serializer.model.history.output.curation import CurationHistoryEntrySerializer
from grow.serializer.schema.common import PAGE_PARAMETERS, DetailSerializer
from grow.serializer.schema.curation import (
    CurationEdgesPageSerializer,
    CurationEntriesPageSerializer,
    CurationEntrySerializer,
    CurationHistoryPageSerializer,
    CurationItemsSerializer,
    CurationListSerializer,
    CurationReviewItemSerializer,
    CurationRowRequestSerializer,
    CurationRuleSerializer,
    CurationRulesSerializer,
    CurationStatusSerializer,
    CurationWrittenEntrySerializer,
    GenreAliasTargetsSerializer,
    PlaceAnchorResolutionSerializer,
    WikidataItemsResultSerializer,
    WikidataResolutionsResultSerializer,
)
from grow.view.permission.IsAdmin import IsAdmin
from grow.view.permission.IsCuratorOrAdmin import IsCuratorOrAdmin
from grow.view.permission.IsPipelineOrAdmin import IsPipelineOrAdmin

# Every list a history entry or a conflict can name; also the OpenAPI enum `CurationListNameEnum`.
EDGE_LIST_NAME = "genre_edges"
"""The name history and review items give the edge rules."""
CURATION_LIST_NAMES = [*CURATION_LISTS, EDGE_LIST_NAME]
REDIRECT_SELF_EDGE_REASON = "redirect_self_edge"


def _entries():
    return CurationEntry.objects.all()


def _serialize(entry: CurationEntry) -> dict[str, Any]:
    return {"uuid": entry.uuid, "row": entry.row, "created_on": entry.created_on, "updated_on": entry.updated_on}


def _serialize_entries(entries: list[CurationEntry]) -> list[dict[str, Any]]:
    """Entries with `pending_genre_creation` and `place_resolution`, resolved for all of them at once."""
    declared = {e.key for e in entries if e.list_name == "genre_additions" and not e.values.get("is_overview")}
    pending = declared - Genre.objects.imported_item_ids(declared)
    places = {e.uuid: e.row["place_id"] for e in entries if e.list_name in PLACE_LISTS and e.row["place_id"]}
    resolved = resolve_places(places.values())
    return [
        {
            **_serialize(e),
            "pending_genre_creation": e.list_name == "genre_additions" and e.key in pending,
            "place_resolution": asdict(resolved[places[e.uuid]]) if e.uuid in places else None,
        }
        for e in entries
    ]


def _written(list_name: str, entry: CurationEntry) -> dict[str, Any]:
    """A write's response. A place anchoring also gets its placement, computed after the write, and a genre origin how
    its place was verified. Both refresh their alerts."""
    [serialized] = _serialize_entries([entry])
    payload = {**serialized, "place_anchor_resolution": None, "place_check": None}
    if list_name in ORIGIN_ALERT_LISTS:
        report_origin_places()
    if list_name == COMBINED_GENRE_TARGETS_LIST:
        report_place_conflicts()
    if list_name == ORIGINS_LIST:
        return {**payload, "place_check": origin_place_check(entry.row["place_id"])}
    if list_name != PLACE_ANCHORINGS_LIST:
        return payload
    loaded = load_place_graph()
    if loaded is None:
        raise RuntimeError("a place anchoring was written without a region map")
    report_place_anchors(loaded)
    return {**payload, "place_anchor_resolution": item_resolution_payload(loaded, entry.row["item_id"])}


def _check_list(list_name: str) -> None:
    if list_name not in CURATION_LISTS:
        raise Http404


def _row(request: Request) -> dict[str, Any]:
    row = request.data.get("row") if isinstance(request.data, dict) else None
    if not isinstance(row, dict):
        raise ValidationError({"row": "Must be an object keyed by the list's columns"})
    return row


SYNTHETIC_RESOLUTIONS_LIST = "synthetic_overview_resolutions"
ORIGIN_ALERT_LISTS = (ORIGINS_LIST, ADDITIONS_LIST)
DUPLICATE_PLACE_LISTS = (PLACE_ANCHORINGS_LIST, COMBINED_GENRE_TARGETS_LIST, IDENTITY_PLACES_LIST)


def _validate(list_name: str, row: dict[str, Any], exclude_pk: Any = None) -> ParsedRow:
    try:
        parsed = check_edit(_entries(), list_name, row, exclude_pk)
    except InvalidRow as e:
        raise ValidationError({"row": e.errors}) from e
    except RowConflict as e:
        raise ValidationError({"row": str(e)}) from e
    _check_overview_write(list_name, parsed, exclude_pk)
    # Kept out of `check_edit`: a Wikidata redirect must apply even if the stored place is unknown, and is then reported.
    if errors := find_origin_place_errors(_entries(), list_name, parsed.key, exclude_pk):
        raise ValidationError({"row": errors})
    if error := find_identity_registry_write_error(_entries(), list_name, parsed, exclude_pk):
        raise ValidationError({"row": error})
    if errors := find_identity_reference_errors(_entries(), list_name, parsed, exclude_pk):
        raise ValidationError({"row": errors})
    if errors := _find_duplicate_place_errors(list_name, parsed.key, exclude_pk):
        raise ValidationError({"row": errors})
    return parsed


def _find_duplicate_place_errors(list_name: str, key: str, exclude_pk: Any) -> dict[str, str]:
    """Why a row is refused: another row of the same owner names the same place under another ID. A row whose key stays
    the same keeps being editable. `genre_origins` has its own check."""
    if list_name not in DUPLICATE_PLACE_LISTS:
        return {}
    if exclude_pk is not None and _entries().filter(pk=exclude_pk, key=key).exists():
        return {}
    owner, place_id = key.split(KEY_SEPARATOR)
    others = _entries().filter(list_name=list_name, key__startswith=f"{owner}{KEY_SEPARATOR}").exclude(pk=exclude_pk)
    if other := find_duplicate_place(others.values_list("key", flat=True), place_id):
        return {"place_id": f"A row already names this place, as {place_of(other)}."}
    return {}


def _check_overview_write(list_name: str, parsed: ParsedRow, exclude_pk: Any) -> None:
    """Refuses the hand-written rows about a generated overview that only grow's own alerts can justify. Kept out of
    `check_edit`, which the Wikidata redirect resolutions also use."""
    overview_errors = find_manual_overview_errors(_entries(), list_name, parsed)
    if overview_errors:
        raise ValidationError({"row": overview_errors})
    stored = None if exclude_pk is None else _entries().get(pk=exclude_pk).row
    if list_name == MERGE_LIST:
        source = parsed.key.split(KEY_SEPARATOR)[0]
        if source.startswith(GENERATED_OVERVIEW_PREFIX):
            raise ValidationError(
                {"row": {"source_item_id": "Merge a generated overview with the merge-overview action of its genre"}}
            )
    if list_name == SYNTHETIC_RESOLUTIONS_LIST and parsed.values.get("action") == "remove":
        item_id = parsed.key
        # The alert is gone after the run that applied the removal, so editing only the reason stays possible.
        if stored is not None and (stored["item_id"], stored["action"]) == (item_id, "remove"):
            return
        if not CurationReviewItem.objects.filter(
            reason=CurationReviewItem.Reason.SYNTHETIC_OVERVIEW_ORPHANED, item_id=item_id
        ).exists():
            raise ValidationError({"row": {"action": f"{item_id} has no open orphaned overview alert"}})


def _apply_essential_songs(list_name: str, *item_ids: str | None, written_key: str | None = None) -> None:
    """Same transaction as the entry write, so a rejected apply rolls the entry back. Kept out of the entry manager:
    `GenreManager` writes these rows mid-update and must not trigger a re-apply from half-written rules."""
    if list_name != ESSENTIAL_SONGS_LIST:
        return
    try:
        required = [written_key.split(KEY_SEPARATOR)[1]] if written_key else []
        apply_essential_songs([i for i in item_ids if i], required)
    except InvalidRow as e:
        raise ValidationError({"row": e.errors}) from e


ORDERINGS = {"key": "key", "-updated_on": "-last_edited_on"}


def _canonical_genres():
    return Genre.objects.all()


def _search(queryset, q: str):
    """Matches `q` against the key, values, reason, or the name of a genre whose QID is the key."""
    qids = _canonical_genres().filter(_name__icontains=q).exclude(wikidata_id=None).values("wikidata_id")
    return queryset.annotate(values_text=Cast("values", TextField())).filter(
        Q(key__icontains=q) | Q(values_text__icontains=q) | Q(reason__icontains=q) | Q(key__in=qids)
    )


def _labels(entries: list[CurationEntry]) -> dict[str, str]:
    """Name of every item id on the page, keyed by id."""
    return resolve_item_labels(item_ids(e.row for e in entries))


def _item_id(request: Request) -> str:
    item_id = request.query_params.get("item_id", "")
    if not re.fullmatch(ITEM_ID_PATTERN, item_id):
        raise ValidationError({"item_id": "Must be a Wikidata QID or a LOCAL:<slug> id"})
    return item_id


def _snapshot_has(column: str, value: str) -> Q:
    fragment = CurationEntry.objects.snapshot_fragment(column, value)
    return Q(old_value__contains=fragment) | Q(new_value__contains=fragment)


def _query(name: str, type_: Any = str, **kwargs: Any) -> OpenApiParameter:
    return OpenApiParameter(name, type_, required=kwargs.pop("required", False), **kwargs)


_ITEM_ID_QUERY = _query("item_id", description="A Wikidata QID or a `LOCAL:<slug>` id.")
_SEARCH_QUERY = _query("q", required=True, description="Matched against ids and names.")
_DELETED = {status.HTTP_204_NO_CONTENT: None}
# The write lock wait is bounded (bound_lock_wait): a held lock answers 503 and nothing is written.
_BUSY = {status.HTTP_503_SERVICE_UNAVAILABLE: OpenApiResponse(description="Curation temporarily busy; retry shortly.")}


class CurationView(APIView):
    authentication_classes = [GoogleIdTokenAuthentication, ApiKeyAuthentication]
    permission_classes = [IsAdmin]


class CurationListsView(CurationView):
    @extend_schema(responses=CurationListSerializer(many=True))
    def get(self, request: Request) -> Response:
        counts = dict(_entries().values("list_name").annotate(count=Count("pk")).values_list("list_name", "count"))
        return Response(
            [
                {
                    "name": name,
                    "key_columns": c.key,
                    "columns": c.columns,
                    "column_specs": c.column_specs(name),
                    "description": c.description,
                    "count": counts.get(name, 0),
                }
                for name, c in CURATION_LISTS.items()
            ]
        )


class CurationEntriesView(CurationView):
    permission_classes = [IsCuratorOrAdmin]

    @extend_schema(
        operation_id="v1_curation_entries_list",
        parameters=[
            _query("ordering", enum=list(ORDERINGS)),
            _query("q", description="Matched against the key, the values, the reason and the key's genre name."),
            *PAGE_PARAMETERS,
        ],
        responses=CurationEntriesPageSerializer,
    )
    def get(self, request: Request, list_name: str) -> Response:
        _check_list(list_name)
        ordering = request.query_params.get("ordering", "key")
        if ordering not in ORDERINGS:
            raise ValidationError({"ordering": f"Must be one of {', '.join(ORDERINGS)}"})
        # `updated_on` stays null until an entry's first edit.
        queryset = _entries().filter(list_name=list_name).annotate(last_edited_on=Coalesce("updated_on", "created_on"))
        q = request.query_params.get("q", "").strip()
        if q:
            queryset = _search(queryset, q)
        paginator = AppPagination()
        page = paginator.paginate_queryset(queryset.order_by(ORDERINGS[ordering], "key"), request, view=self)
        entries = list(page or [])
        response = paginator.get_paginated_response(_serialize_entries(entries))
        response.data["labels"] = _labels(entries)
        return response

    @extend_schema(
        request=CurationRowRequestSerializer,
        responses={status.HTTP_201_CREATED: CurationWrittenEntrySerializer, **_BUSY},
    )
    @transaction.atomic
    def post(self, request: Request, list_name: str) -> Response:
        _check_list(list_name)
        bound_lock_wait(_entries())
        row = _row(request)
        if list_name == GENRE_ALIAS_LIST:
            row = prepare_alias_write(row)
        parsed = _validate(list_name, row)
        try:
            entry = CurationEntry.objects.create(
                actor=request.user,
                list_name=list_name,
                key=parsed.key,
                values=parsed.values,
                reason=parsed.reason,
            )
        except InvalidRow as e:
            raise ValidationError({"row": e.errors}) from e
        _apply_essential_songs(list_name, entry.row.get("item_id"), written_key=entry.key)
        return Response(_written(list_name, entry), status=status.HTTP_201_CREATED)


class CurationEntryView(CurationView):
    permission_classes = [IsCuratorOrAdmin]

    def _get(self, list_name: str, uuid: str) -> CurationEntry:
        _check_list(list_name)
        lock_writes(_entries(), projects_names=list_name == "label_overrides")
        return get_object_or_404(_entries(), list_name=list_name, uuid=uuid)

    @extend_schema(operation_id="v1_curation_entries_retrieve", responses=CurationEntrySerializer)
    def get(self, request: Request, list_name: str, uuid: str) -> Response:
        _check_list(list_name)
        [entry] = _serialize_entries([get_object_or_404(_entries(), list_name=list_name, uuid=uuid)])
        return Response(entry)

    @extend_schema(
        request=CurationRowRequestSerializer,
        responses={status.HTTP_200_OK: CurationWrittenEntrySerializer, **_BUSY},
    )
    @transaction.atomic
    def patch(self, request: Request, list_name: str, uuid: str) -> Response:
        bound_lock_wait(_entries())
        if list_name == GENRE_ALIAS_LIST or list_name in ORIGIN_ALERT_LISTS:
            lock_writes(_entries())
        entry = self._get(list_name, uuid)
        old_item_id = entry.row.get("item_id")
        row = _row(request)
        row = prepare_alias_write(row, entry) if list_name == GENRE_ALIAS_LIST else {**entry.row, **row}
        parsed = _validate(list_name, row, exclude_pk=entry.pk)
        try:
            entry = CurationEntry.objects.update_instance(
                entry, actor=request.user, key=parsed.key, values=parsed.values, reason=parsed.reason
            )
        except InvalidRow as e:
            raise ValidationError({"row": e.errors}) from e
        _apply_essential_songs(list_name, old_item_id, entry.row.get("item_id"), written_key=entry.key)
        return Response(_written(list_name, entry))

    @extend_schema(responses={**_DELETED, **_BUSY})
    @transaction.atomic
    def delete(self, request: Request, list_name: str, uuid: str) -> Response:
        bound_lock_wait(_entries())
        if list_name == GENRE_ALIAS_LIST:
            lock_writes(_entries())
        entry = self._get(list_name, uuid)
        if list_name in FROZEN_LISTS:
            raise ValidationError({"row": FROZEN_LISTS[list_name]})
        item_id = entry.row.get("item_id")
        graph_error = find_graph_removal_error(_entries(), entry)
        if graph_error:
            raise ValidationError({"row": graph_error})
        if error := find_identity_registry_write_error(_entries(), list_name, None, entry.pk):
            raise ValidationError({"row": error})
        CurationEntry.objects.delete_instance(entry, actor=request.user)
        if list_name == PLACE_ANCHORINGS_LIST:
            report_place_anchors(load_place_graph())
        if list_name == COMBINED_GENRE_TARGETS_LIST:
            report_place_conflicts()
        if list_name in ORIGIN_ALERT_LISTS:
            report_origin_places()
        _apply_essential_songs(list_name, item_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _item_id_field(**kwargs) -> serializers.RegexField:
    return serializers.RegexField(rf"^(?:{ITEM_ID_PATTERN})$", **kwargs)


class _StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data: Any) -> dict[str, Any]:
        if isinstance(data, dict) and (unknown := set(data) - set(self.fields)):
            raise ValidationError(dict.fromkeys(sorted(unknown), "Unknown field"))
        return super().to_internal_value(data)


def _serialize_edge(rule: GenreEdgeRule) -> dict[str, Any]:
    return {"uuid": rule.uuid, "row": rule.row, "created_on": rule.created_on, "updated_on": rule.updated_on}


def _edge_labels(rules: list[GenreEdgeRule]) -> dict[str, str]:
    return resolve_item_labels(item_ids(r.row for r in rules))


def _edge_errors(e: DjangoValidationError | InvalidRow) -> dict[str, Any]:
    if isinstance(e, InvalidRow):
        return e.errors
    if hasattr(e, "error_dict"):
        return {("edge" if field == "__all__" else field): messages for field, messages in e.message_dict.items()}
    return {"edge": e.messages}


class _EdgeSerializer(_StrictSerializer):
    item_id = _item_id_field()
    relation = serializers.ChoiceField(choices=GenreEdgeRule.Relation.choices)
    target_item_id = _item_id_field()
    action = serializers.ChoiceField(choices=GenreEdgeRule.Action.choices)
    reason = serializers.CharField(required=False, allow_blank=True, default="", trim_whitespace=False)


class _EdgePatchSerializer(_StrictSerializer):
    relation = serializers.ChoiceField(choices=GenreEdgeRule.Relation.choices, required=False)
    target_item_id = _item_id_field(required=False)
    action = serializers.ChoiceField(choices=GenreEdgeRule.Action.choices, required=False)
    reason = serializers.CharField(required=False, allow_blank=True, trim_whitespace=False)


_EDGE_REFUSED = OpenApiResponse(
    description="The rule is refused. A classification assert under an overview cannot be created or edited: anchor "
    "a genre in `place_anchorings`; pin a Wikidata overview in `tradition_placement_overrides` or correct the place hierarchy."
)


class CurationEdgesView(CurationView):
    """The curated genre edges: classification, derivation and influence decisions, asserted or prohibited."""

    permission_classes = [IsCuratorOrAdmin]

    @extend_schema(
        operation_id="v1_curation_edges_list",
        parameters=[
            _query("item_id", description="Edges whose item or target is this id."),
            _query("relation", enum=list(GenreEdgeRule.Relation.values)),
            _query("q", description="Matched against the ids, the reason and the ids' genre names."),
            *PAGE_PARAMETERS,
        ],
        responses=CurationEdgesPageSerializer,
    )
    def get(self, request: Request) -> Response:
        queryset = edge_rules()
        if "item_id" in request.query_params:
            queryset = find_edge_rules(_item_id(request))
        relation = request.query_params.get("relation")
        if relation:
            if relation not in GenreEdgeRule.Relation.values:
                raise ValidationError({"relation": f"Must be one of {', '.join(GenreEdgeRule.Relation.values)}"})
            queryset = queryset.filter(relation=relation)
        q = request.query_params.get("q", "").strip()
        if q:
            qids = _canonical_genres().filter(_name__icontains=q).exclude(wikidata_id=None).values("wikidata_id")
            queryset = queryset.filter(
                Q(item_id__icontains=q)
                | Q(target_item_id__icontains=q)
                | Q(reason__icontains=q)
                | Q(item_id__in=qids)
                | Q(target_item_id__in=qids)
            )
        paginator = AppPagination()
        page = paginator.paginate_queryset(
            queryset.order_by("item_id", "relation", "target_item_id"), request, view=self
        )
        rules = list(page or [])
        response = paginator.get_paginated_response([_serialize_edge(r) for r in rules])
        response.data["labels"] = _edge_labels(rules)
        return response

    @extend_schema(
        request=_EdgeSerializer,
        responses={
            status.HTTP_201_CREATED: CurationRuleSerializer,
            status.HTTP_400_BAD_REQUEST: _EDGE_REFUSED,
            **_BUSY,
        },
    )
    @transaction.atomic
    def post(self, request: Request) -> Response:
        bound_lock_wait(edge_rules())
        serializer = _EdgeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            rule = GenreEdgeRule.objects.create(actor=request.user, **serializer.validated_data)
        except (DjangoValidationError, InvalidRow) as e:
            raise ValidationError(_edge_errors(e)) from e
        return Response(_serialize_edge(rule), status=status.HTTP_201_CREATED)


class _GenreCreationSerializer(_StrictSerializer):
    name = serializers.CharField(max_length=settings.CRITERIA_NAME_LEN_MAX)
    parent = serializers.UUIDField()


class _DeclaredGenreSerializer(serializers.Serializer):
    item_id = serializers.CharField()
    name = serializers.CharField()
    parent = serializers.UUIDField()


class CurationGenresView(CurationView):
    @extend_schema(
        operation_id="v1_curation_genres_create",
        description="Declares a genre as curation only; the next graph import creates it under the returned item id.",
        request=_GenreCreationSerializer,
        responses={status.HTTP_201_CREATED: _DeclaredGenreSerializer, **_BUSY},
    )
    @transaction.atomic
    def post(self, request: Request) -> Response:
        bound_lock_wait(_entries())
        serializer = _GenreCreationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        name, parent = serializer.validated_data["name"], serializer.validated_data["parent"]
        item_id = Genre.objects.declare_genre(name, parent, request.user)
        return Response({"item_id": item_id, "name": name, "parent": parent}, status=status.HTTP_201_CREATED)


class CurationGenreView(CurationView):
    @extend_schema(
        operation_id="v1_curation_genres_cancel",
        description="Cancels a genre declaration no import has created yet.",
        responses={
            **_DELETED,
            status.HTTP_404_NOT_FOUND: OpenApiResponse(description="No pending genre creation has this id."),
            status.HTTP_409_CONFLICT: object_schema({"detail": {"type": "string"}}),
            **_BUSY,
        },
    )
    @transaction.atomic
    def delete(self, request: Request, item_id: str) -> Response:
        bound_lock_wait(_entries())
        try:
            Genre.objects.cancel_declared_genre(item_id, request.user)
        except PendingGenreNotFound as e:
            raise Http404("No pending genre creation has this id") from e
        except PendingGenreInUse as e:
            return Response({"detail": str(e)}, status=status.HTTP_409_CONFLICT)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _check_local_placement_kept(rule: GenreEdgeRule) -> None:
    """A `LOCAL:` item keeps its classification while it is declared: refuse the write that drops it."""
    if rule.relation != GenreEdgeRule.Relation.CLASSIFICATION or rule.action != GenreEdgeRule.Action.ASSERT:
        return
    keys = stored_entry_keys()
    message = find_local_genre_removal_error(keys, edge_rules().exclude(pk=rule.pk), {rule.item_id})
    if message:
        raise ValidationError({"row": message})


class CurationEdgeView(CurationView):
    permission_classes = [IsCuratorOrAdmin]

    def _get(self, uuid: str) -> GenreEdgeRule:
        bound_lock_wait(edge_rules())
        lock_writes(edge_rules())
        return get_object_or_404(edge_rules(), uuid=uuid)

    @extend_schema(operation_id="v1_curation_edges_retrieve", responses=CurationRuleSerializer)
    def get(self, request: Request, uuid: str) -> Response:
        return Response(_serialize_edge(get_object_or_404(edge_rules(), uuid=uuid)))

    @extend_schema(
        request=_EdgePatchSerializer,
        responses={
            status.HTTP_200_OK: CurationRuleSerializer,
            status.HTTP_400_BAD_REQUEST: _EDGE_REFUSED,
            **_BUSY,
        },
    )
    @transaction.atomic
    def patch(self, request: Request, uuid: str) -> Response:
        rule = self._get(uuid)
        serializer = _EdgePatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        changes = serializer.validated_data
        if any(changes.get(field, getattr(rule, field)) != getattr(rule, field) for field in ("relation", "action")):
            _check_local_placement_kept(rule)
        try:
            rule = GenreEdgeRule.objects.update_instance(rule, actor=request.user, **serializer.validated_data)
        except (DjangoValidationError, InvalidRow) as e:
            raise ValidationError(_edge_errors(e)) from e
        return Response(_serialize_edge(rule))

    @extend_schema(responses={**_DELETED, **_BUSY})
    @transaction.atomic
    def delete(self, request: Request, uuid: str) -> Response:
        rule = self._get(uuid)
        _check_local_placement_kept(rule)
        GenreEdgeRule.objects.delete_instance(rule, actor=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CurationRulesView(CurationView):
    """Every canonical entry and edge referencing an item."""

    @extend_schema(parameters=[_query("item_id", required=True)], responses=CurationRulesSerializer)
    def get(self, request: Request) -> Response:
        item_id = _item_id(request)
        entries = list(find_item_rules(_entries(), item_id).order_by("list_name", "key"))
        edges = list(find_edge_rules(item_id).order_by("item_id", "relation", "target_item_id"))
        return Response(
            {
                "results": [
                    {"list_name": e.list_name, **payload}
                    for e, payload in zip(entries, _serialize_entries(entries), strict=True)
                ],
                "edges": [_serialize_edge(r) for r in edges],
                "labels": {**_labels(entries), **_edge_labels(edges)},
            }
        )


class CurationHistoryView(CurationView):
    """Edits to canonical entries and edges, newest first, optionally narrowed to a `list`, an `entry` uuid or an `item_id`."""

    @extend_schema(
        parameters=[
            _query(
                "list",
                description=(
                    "A curation list or `genre_edges`. A renamed list's current name also returns the edits "
                    "recorded under its former names. Snapshots keep the `list_name` of their time."
                ),
            ),
            _query("entry", OpenApiTypes.UUID),
            _ITEM_ID_QUERY,
            *PAGE_PARAMETERS,
        ],
        responses=CurationHistoryPageSerializer,
    )
    def get(self, request: Request) -> Response:
        params = request.query_params
        content_types = ContentType.objects.get_for_models(CurationEntry, GenreEdgeRule).values()
        queryset = HistoryEntry.objects.filter(content_type__in=content_types)
        if "list" in params:
            list_name = params["list"]
            if list_name not in CURATION_LIST_NAMES:
                raise ValidationError({"list": "Unknown curation list"})
            if list_name == EDGE_LIST_NAME:
                query = Q(content_type=ContentType.objects.get_for_model(GenreEdgeRule))
            else:
                query = Q()
                # A renamed list's edits stay under the `list_name` of their time.
                for name in (list_name, *FORMER_LIST_NAMES.get(list_name, ())):
                    query |= _snapshot_has("list_name", name)
            queryset = queryset.filter(query)
        if "entry" in params:
            try:
                queryset = queryset.filter(content_uuid=uuid.UUID(params["entry"]))
            except ValueError as e:
                raise ValidationError({"entry": "Must be a uuid"}) from e
        if "item_id" in params:
            item_id = _item_id(request)
            query = Q()
            for column in HISTORY_ITEM_ID_COLUMNS:
                query |= _snapshot_has(column, item_id)
            queryset = queryset.filter(query)
        paginator = AppPagination()
        page = paginator.paginate_queryset(
            queryset.select_related("actor__profile").order_by("-created_on"), request, view=self
        )
        response = paginator.get_paginated_response(CurationHistoryEntrySerializer(page, many=True).data)
        snapshots = [v for h in page or [] for v in (h.old_value, h.new_value)]
        response.data["labels"] = resolve_item_labels(snapshot_item_ids(snapshots))
        return response


class CurationStatusView(CurationView):
    """Which pipeline export the genre trees were last built from, and how many entries were edited since."""

    @extend_schema(responses=CurationStatusSerializer)
    def get(self, request: Request) -> Response:
        state = CurationSyncState.load()
        return Response({"applied_export_on": state.applied_export_on, "pending_count": state.pending_count})


def _serialize_violation(violation: Violation) -> dict[str, Any]:
    return {"kind": violation.kind, "message": violation.message, "item_ids": sorted(violation.items)}


class CurationExportView(CurationView):
    """Every list, and the genre edge rules (`edges`), as CSV-ready rows (header order, snake_case, booleans as "true"/""): the pipeline's input.

    `exported_on` is the export's instant: the pipeline carries it into Gold and sends it back on tree import, so grow
    knows which export the imported tree was built from.
    """

    permission_classes = [IsPipelineOrAdmin]
    renderer_classes = [JSONRenderer]

    @extend_schema(
        responses={
            status.HTTP_200_OK: component_ref("CurationExport"),
            status.HTTP_409_CONFLICT: object_schema(
                {
                    "detail": {"type": "string"},
                    "violations": {
                        "type": "array",
                        "items": object_schema(
                            {
                                "kind": {"type": "string"},
                                "message": {"type": "string"},
                                "item_ids": {"type": "array", "items": {"type": "string"}},
                            }
                        ),
                    },
                }
            ),
        },
    )
    @transaction.atomic
    def get(self, request: Request) -> Response:
        lock_writes(_entries())
        violations = find_stored_violations()
        if violations:
            return Response(
                {
                    "detail": "The stored rule set is invalid",
                    "violations": [_serialize_violation(v) for v in violations],
                },
                status=status.HTTP_409_CONFLICT,
            )
        exported_on = timezone.now()
        export, revisions = curation_export_body()
        export["exported_on"] = exported_on.isoformat()
        if request.auth.role == "pipeline":
            # The pipeline's copy, kept whole: a later import checks what it was built from against it.
            CurationExport.record(exported_on, export, CurationSyncState.load().applied_export_on, revisions)
        return Response(export)


class _CurationItemSerializer(serializers.Serializer):
    """An item id of a curation entry (`list` + `key`) or of an edge rule (`rule_id`, or `list` `genre_edges` with its
    `decision_id` as `key`)."""

    rule_id = serializers.CharField(max_length=DECISION_ID_MAX_LENGTH, trim_whitespace=False, required=False)
    list = serializers.ChoiceField(choices=CURATION_LIST_NAMES, required=False)
    key = serializers.CharField(max_length=KEY_MAX_LENGTH, trim_whitespace=False, required=False)
    column = serializers.ChoiceField(choices=sorted(ITEM_ID_COLUMNS))

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs.get("list") == EDGE_LIST_NAME and "key" in attrs and "rule_id" not in attrs:
            attrs.pop("list")
            attrs["rule_id"] = attrs.pop("key")
        if "rule_id" in attrs:
            if "list" in attrs or "key" in attrs:
                raise ValidationError({"rule_id": "Can't be combined with list and key"})
            if attrs["column"] not in RULE_ITEM_COLUMNS:
                raise ValidationError({"column": "Must be item_id or target_item_id for a rule_id"})
            return attrs
        if "list" not in attrs or "key" not in attrs:
            raise ValidationError({"rule_id": "Required unless list and key are given"})
        if attrs["list"] == GENRE_ALIAS_LIST:
            raise ValidationError({"list": "Genre aliases are reviewed through the Gold match report"})
        columns = CURATION_LISTS[attrs["list"]].columns
        if attrs["column"] not in columns:
            raise ValidationError({"column": f"Not a column of {attrs['list']}"})
        return attrs


class _RemapSerializer(_CurationItemSerializer):
    to = _item_id_field()

    def get_fields(self) -> dict[str, serializers.Field]:
        return {**super().get_fields(), "from": _item_id_field()}  # `from` is a Python keyword


class _ItemRefSerializer(_StrictSerializer):
    id = _item_id_field()
    label = serializers.CharField(allow_null=True, allow_blank=True, trim_whitespace=False)


class _EvidenceSerializer(_StrictSerializer):
    label = serializers.CharField(required=False, allow_blank=True, trim_whitespace=False)
    modified = serializers.DateTimeField(required=False, default_timezone=UTC)
    instance_of = _ItemRefSerializer(many=True, required=False)
    subclass_of = _ItemRefSerializer(many=True, required=False)
    has_indigenous_to = serializers.BooleanField(required=False)
    conflict_list = serializers.ChoiceField(choices=CURATION_LIST_NAMES, required=False)
    detail = serializers.CharField(required=False, allow_blank=False, max_length=500)

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        value = super().to_internal_value(data)
        if "modified" in value:
            value["modified"] = value["modified"].isoformat()
        return value


class _ReviewItemSerializer(_CurationItemSerializer):
    item_id = _item_id_field()
    reason = serializers.ChoiceField(
        choices=[
            choice
            for choice in CurationReviewItem.Reason.choices
            if choice[0]
            not in (
                *CurationReviewItem.SYNTHETIC_OVERVIEW_REASONS,
                *CurationReviewItem.GENRE_ALIAS_REASONS,
                *CurationReviewItem.GRAPH_REASONS,
                *CurationReviewItem.ORIGIN_PLACE_REASONS,
                *CurationReviewItem.PLACE_CONFLICT_REASONS,
            )
        ]
        + [(REDIRECT_SELF_EDGE_REASON, "Redirect Self Edge")]
    )
    target = _item_id_field(required=False, allow_null=True)
    evidence = _EvidenceSerializer(required=False, allow_null=True)


class _WikidataResolutionsSerializer(serializers.Serializer):
    remaps = _RemapSerializer(many=True)
    review = _ReviewItemSerializer(many=True)


class CurationWikidataResolutionsView(CurationView):
    """The pipeline's Wikidata resolution of curation item ids: redirects to remap, and ids it couldn't resolve."""

    permission_classes = [IsPipelineOrAdmin]

    @extend_schema(request=_WikidataResolutionsSerializer, responses=WikidataResolutionsResultSerializer)
    def post(self, request: Request) -> Response:
        serializer = _WikidataResolutionsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(apply_wikidata_resolutions(**serializer.validated_data))


class _WikidataItemSerializer(_StrictSerializer):
    id = _item_id_field()
    label = serializers.CharField(trim_whitespace=False)


class _WikidataItemsSerializer(serializers.Serializer):
    items = _WikidataItemSerializer(many=True)


class CurationWikidataItemsView(CurationView):
    """The pipeline's catalog of every Wikidata item it knows, pruned ones included: replaces the previous one."""

    permission_classes = [IsPipelineOrAdmin]

    @extend_schema(request=_WikidataItemsSerializer, responses=WikidataItemsResultSerializer)
    @transaction.atomic
    def post(self, request: Request) -> Response:
        serializer = _WikidataItemsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        items = {i["id"]: i["label"] for i in serializer.validated_data["items"]}
        WikidataItem.objects.all().delete()
        WikidataItem.objects.bulk_create(WikidataItem(item_id=k, label=v) for k, v in items.items())
        return Response({"itemCount": len(items)})


ITEM_SEARCH_LIMIT = 20


class CurationItemsView(CurationView):
    """Items matching `q` by id or name, for an admin to pick one: the grow genres, the catalog and pending additions."""

    @extend_schema(parameters=[_SEARCH_QUERY], responses=CurationItemsSerializer)
    def get(self, request: Request) -> Response:
        q = request.query_params.get("q", "").strip()
        if not q:
            raise ValidationError({"q": "Required"})
        ids = set(
            WikidataItem.objects.filter(Q(item_id__iexact=q) | Q(label__icontains=q)).values_list("item_id", flat=True)[
                :ITEM_SEARCH_LIMIT
            ]
        )
        ids |= set(
            _canonical_genres()
            .filter(Q(_name__icontains=q) | Q(wikidata_id__iexact=q))
            .exclude(wikidata_id=None)
            .values_list("wikidata_id", flat=True)[:ITEM_SEARCH_LIMIT]
        )
        ids |= set(
            _entries()
            .filter(list_name__in=ADDITION_LISTS)
            .annotate(values_text=Cast("values", TextField()))
            .filter(Q(key__iexact=q) | Q(values_text__icontains=q))
            .values_list("key", flat=True)[:ITEM_SEARCH_LIMIT]
        )
        labels = resolve_item_labels(ids)
        results = [
            {"id": i, "label": labels[i]}
            for i in sorted(ids, key=lambda i: (labels.get(i, "~").lower(), i))
            if i in labels
        ]
        return Response({"results": results[:ITEM_SEARCH_LIMIT]})


class GenreAliasTargetsView(CurationView):
    permission_classes = [IsCuratorOrAdmin]

    @extend_schema(
        parameters=[_SEARCH_QUERY],
        responses={
            status.HTTP_200_OK: GenreAliasTargetsSerializer,
            status.HTTP_503_SERVICE_UNAVAILABLE: OpenApiResponse(
                description="The genre alias catalogue is not published yet (api-kit error envelope)."
            ),
        },
    )
    def get(self, request: Request) -> Response:
        q = request.query_params.get("q", "").strip()
        if not q:
            raise ValidationError({"q": "Required"})
        return Response(search_alias_targets(q, ITEM_SEARCH_LIMIT))


def _review_list(item: CurationReviewItem) -> str | None:
    """None for an alert which concerns no list or rule."""
    return EDGE_LIST_NAME if item.rule else item.list_name


def _review_key(item: CurationReviewItem) -> str | None:
    return item.rule.decision_id if item.rule else item.key


class PlaceAnchorResolutionView(CurationView):
    """The placement a genre's anchors would get, with `place_id` counted as added: shown before a curator writes it."""

    permission_classes = [IsCuratorOrAdmin]

    @extend_schema(
        parameters=[
            OpenApiParameter("item_id", OpenApiTypes.STR, required=True),
            OpenApiParameter("place_id", OpenApiTypes.STR, required=False, description="A place to preview as added."),
        ],
        responses=PlaceAnchorResolutionSerializer,
    )
    def get(self, request: Request) -> Response:
        item_id = request.query_params.get("item_id")
        if not item_id:
            raise ValidationError({"item_id": "Required"})
        place_id = request.query_params.get("place_id") or None
        loaded = load_place_graph()
        if loaded is None:
            raise ValidationError({"place_id": "No region map imported yet"})
        if place_id is not None:
            resolution = resolve_places([place_id])[place_id]
            if resolution.effective(place_id) not in loaded.graph:
                raise ValidationError({"place_id": unresolved_error(place_id, resolution)})
        return Response(item_resolution_payload(loaded, item_id, add=place_id))


def _review_reason(item: CurationReviewItem) -> str:
    """A redirect onto the rule's other end is told apart from a clash with another rule: only grow holds both ends."""
    if item.reason == CurationReviewItem.Reason.REDIRECT_CONFLICT and item.rule:
        other_end = item.rule.target_item_id if item.column == "item_id" else item.rule.item_id
        if item.target_item_id == other_end:
            return REDIRECT_SELF_EDGE_REASON
    return item.reason


class CurationReviewView(CurationView):
    """The curation item ids the pipeline's last report couldn't resolve, for an admin to fix."""

    @extend_schema(responses=CurationReviewItemSerializer(many=True))
    def get(self, request: Request) -> Response:
        items = sorted(
            CurationReviewItem.objects.select_related("rule"),
            key=lambda i: (_review_list(i) or "", _review_key(i) or "", i.column, i.item_id),
        )
        return Response(
            [
                {
                    "rule_id": i.rule.decision_id if i.rule else None,
                    "list": _review_list(i),
                    "key": _review_key(i),
                    "column": i.column,
                    "item_id": i.item_id,
                    "reason": _review_reason(i),
                    "target": i.target_item_id,
                    "evidence": i.evidence,
                    "reported_on": i.reported_on,
                }
                for i in items
            ]
        )
