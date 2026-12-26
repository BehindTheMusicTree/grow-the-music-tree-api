import re

from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from the_music_tree_api_kit.view.pagination.AppPagination import AppPagination
from the_music_tree_grow_contracts import first_error, load_schema, source_differences_errors

from grow.model.curation.SourceDifference import SourceDifference
from grow.model.curation.SourceDifferenceReport import SourceDifferenceReport
from grow.openapi.documents import component_ref
from grow.serializer.schema.common import PAGE_PARAMETERS
from grow.serializer.schema.curation import (
    SourceDifferenceSerializer,
    SourceDifferencesPageSerializer,
    SourceDifferencesResultSerializer,
)
from grow.view.curation import CurationView
from grow.view.permission.IsAdmin import IsAdmin
from grow.view.permission.IsPipelineOrAdmin import IsPipelineOrAdmin

_PROPERTIES = load_schema("source_differences")["properties"]
OBJECT_TYPES = _PROPERTIES["objectType"]["enum"]
FIELDS = _PROPERTIES["differences"]["items"]["properties"]["field"]["enum"]
SOURCE_PATTERN = _PROPERTIES["differences"]["items"]["properties"]["source"]["pattern"]
_BATCH_SIZE = 1000


class SourceDifferencesView(CurationView):
    """The differences between the sources and the reference, as the pipeline's last report listed them."""

    parser_classes = [JSONParser]
    """Keys are read as the contract writes them, not recased."""

    def get_permissions(self) -> list[BasePermission]:
        return [IsPipelineOrAdmin() if self.request.method == "POST" else IsAdmin()]

    @extend_schema(
        request={"application/json": component_ref("SourceDifferences")},
        extensions={"x-grow-required-body": True},
        responses=SourceDifferencesResultSerializer,
        description=(
            "The `source_differences` document, validated against its schema. Replaces every difference of its object "
            "type; an invalid document changes nothing."
        ),
    )
    def post(self, request: Request) -> Response:
        document = request.data
        if not isinstance(document, dict):
            raise ValidationError({"non_field_errors": ["Expected a JSON object."]})
        if (error := first_error("source_differences", document)) is not None:
            raise ValidationError({"non_field_errors": [error]})
        if errors := source_differences_errors(document):
            raise ValidationError({"non_field_errors": errors[:1]})
        object_type, rows = document["objectType"], document["differences"]

        with transaction.atomic():
            # The row lock makes concurrent reports of a type apply one after the other.
            report, _ = SourceDifferenceReport.objects.select_for_update().get_or_create(
                object_type=object_type, defaults={"reported_on": timezone.now(), "count": 0}
            )
            report.differences.all().delete()
            SourceDifference.objects.bulk_create(
                (
                    SourceDifference(
                        report=report,
                        object_id=row["objectId"],
                        object_label=row["objectLabel"],
                        object_kind=row["objectKind"],
                        field=row["field"],
                        source=row["source"],
                        source_value=row["sourceValue"],
                        suggested_value=row["suggestedValue"],
                        reference_value=row["referenceValue"],
                        value_label=row["valueLabel"],
                    )
                    for row in rows
                ),
                batch_size=_BATCH_SIZE,
            )
            report.reported_on, report.count = timezone.now(), len(rows)
            report.save(update_fields=["reported_on", "count"])

        return Response({"object_type": object_type, "count": len(rows)})

    @extend_schema(
        parameters=[
            OpenApiParameter("object_type", str, required=True, enum=OBJECT_TYPES),
            OpenApiParameter("field", str, required=False, enum=FIELDS),
            OpenApiParameter("source", str, required=False, description="Exact source name."),
            *PAGE_PARAMETERS,
        ],
        responses=SourceDifferencesPageSerializer,
    )
    def get(self, request: Request) -> Response:
        params = request.query_params
        object_type = params.get("object_type")
        if object_type not in OBJECT_TYPES:
            raise ValidationError({"object_type": f"Must be one of {', '.join(OBJECT_TYPES)}"})
        queryset = SourceDifference.objects.all()
        if "field" in params:
            if params["field"] not in FIELDS:
                raise ValidationError({"field": f"Must be one of {', '.join(FIELDS)}"})
            queryset = queryset.filter(field=params["field"])
        if "source" in params:
            # A NUL would fail in the database.
            if not re.search(SOURCE_PATTERN, params["source"]):
                raise ValidationError({"source": f"Must match {SOURCE_PATTERN}"})
            queryset = queryset.filter(source=params["source"])
        paginator = AppPagination()
        with transaction.atomic():
            # The lock a report takes: the count, the rows and the report come from the same one.
            report = SourceDifferenceReport.objects.select_for_update().filter(pk=object_type).first()
            page = paginator.paginate_queryset(
                queryset.filter(report=report).order_by(
                    "field", "object_label", "object_id", "source", "source_value", "pk"
                )
                if report
                else queryset.none(),
                request,
                view=self,
            )
            response = paginator.get_paginated_response(SourceDifferenceSerializer(page, many=True).data)
        response.data["report"] = report and {"reported_on": report.reported_on, "count": report.count}
        return response
