"""Output shapes of the curation views (`grow/view/curation.py`), declared only so the OpenAPI schema can describe them."""

from rest_framework import serializers

from grow.curation.origin_places import PLACE_CHECKS
from grow.curation.place_ids import PlaceStatus
from grow.serializer.model.history.output.curation import CurationHistoryEntrySerializer
from grow.serializer.schema.common import paginated_serializer


def _labels() -> serializers.DictField:
    return serializers.DictField(child=serializers.CharField(), help_text="Name of every item id listed, keyed by id.")


class CurationRuleSerializer(serializers.Serializer):
    """A curation entry or an edge rule: `row` keeps the list's snake_case columns (the camelCase renderer skips it)."""

    uuid = serializers.UUIDField()
    row = serializers.DictField()
    created_on = serializers.DateTimeField()
    updated_on = serializers.DateTimeField(allow_null=True, help_text="Null until the first edit.")


class PlaceResolutionSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=[status.value for status in PlaceStatus])
    place_id = serializers.CharField(allow_null=True, help_text="The current ID, null when retired or unknown.")
    reason = serializers.CharField(allow_null=True, help_text="Why the place was retired.")


class CurationEntrySerializer(CurationRuleSerializer):
    pending_genre_creation = serializers.BooleanField(
        help_text="True for a `genre_additions` genre no import has created yet. Cancelling it can still be refused."
    )
    place_resolution = PlaceResolutionSerializer(
        allow_null=True,
        help_text="What the row's `place_id` resolves to, null for lists without curated places; `row` keeps the "
        "stored ID.",
    )


class PlaceAnchorTargetSerializer(serializers.Serializer):
    place_id = serializers.CharField()
    overview_id = serializers.CharField(allow_null=True, help_text="Null when Gold generates the overview.")
    generated = serializers.BooleanField()
    curated = serializers.BooleanField(help_text="True when a curator anchored the place, not the region map.")


class PlaceAnchorRedundantSerializer(serializers.Serializer):
    place_id = serializers.CharField()
    kept_place_ids = serializers.ListField(child=serializers.CharField())
    curated = serializers.BooleanField()


class PlaceAnchorResolutionSerializer(serializers.Serializer):
    """Where a genre's place anchors land, and which anchors a more specific one makes redundant."""

    targets = PlaceAnchorTargetSerializer(many=True)
    redundant = PlaceAnchorRedundantSerializer(many=True)


class CurationWrittenEntrySerializer(CurationEntrySerializer):
    """A curation write's response: the placement preview is null for every list but `place_anchorings`, and the place
    check for every list but `genre_origins`."""

    place_anchor_resolution = PlaceAnchorResolutionSerializer(allow_null=True)
    place_check = serializers.ChoiceField(
        choices=PLACE_CHECKS,
        allow_null=True,
        help_text="How the origin place was verified: `known`, `pending_addition` (in `entity_additions`, waiting for "
        "the next pipeline run) or `unverified` (no accepted places imported).",
    )


class CurationRowRequestSerializer(serializers.Serializer):
    row = serializers.DictField(help_text="The list's columns, snake_case. A PATCH merges it into the stored row.")


CurationEntriesPageSerializer = paginated_serializer(
    "CurationEntriesPageSerializer", CurationEntrySerializer, labels=_labels()
)
CurationEdgesPageSerializer = paginated_serializer(
    "CurationEdgesPageSerializer", CurationRuleSerializer, labels=_labels()
)
CurationHistoryPageSerializer = paginated_serializer(
    "CurationHistoryPageSerializer", CurationHistoryEntrySerializer, labels=_labels()
)


class CurationColumnSpecSerializer(serializers.Serializer):
    name = serializers.CharField()
    kind = serializers.ChoiceField(choices=["item_id", "tradition_id", "qid", "entity_id", "int", "bool", "text"])
    optional = serializers.BooleanField()
    choices = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        help_text="Accepted values, present only on a column with a closed value set.",
    )


class CurationListSerializer(serializers.Serializer):
    name = serializers.CharField()
    key_columns = serializers.ListField(child=serializers.CharField())
    columns = serializers.ListField(child=serializers.CharField())
    column_specs = CurationColumnSpecSerializer(many=True)
    description = serializers.CharField()
    count = serializers.IntegerField(help_text="Canonical entries in the list.")


class CurationListRuleSerializer(CurationEntrySerializer):
    list_name = serializers.CharField()


class CurationRulesSerializer(serializers.Serializer):
    results = CurationListRuleSerializer(many=True)
    edges = CurationRuleSerializer(many=True)
    labels = _labels()


class CurationStatusSerializer(serializers.Serializer):
    applied_export_on = serializers.DateTimeField(allow_null=True)
    pending_count = serializers.IntegerField()


class WikidataResolutionsResultSerializer(serializers.Serializer):
    remapped_count = serializers.IntegerField()
    review_count = serializers.IntegerField()


class WikidataItemsResultSerializer(serializers.Serializer):
    item_count = serializers.IntegerField()


class CurationItemSerializer(serializers.Serializer):
    id = serializers.CharField()
    label = serializers.CharField()


class CurationItemsSerializer(serializers.Serializer):
    results = CurationItemSerializer(many=True)


class GenreAliasTargetItemSerializer(CurationItemSerializer):
    tree = serializers.ChoiceField(choices=["global", "regional", "local"])


class GenreAliasTargetsSerializer(serializers.Serializer):
    published_on = serializers.DateTimeField(allow_null=True)
    curation_exported_on = serializers.DateTimeField(allow_null=True)
    results = GenreAliasTargetItemSerializer(many=True)


class CurationReviewItemSerializer(serializers.Serializer):
    rule_id = serializers.CharField(allow_null=True, help_text="An edge rule's decision_id.")
    list = serializers.CharField(allow_null=True, help_text="Null for an alert about no list or rule.")
    key = serializers.CharField(allow_null=True)
    column = serializers.CharField()
    item_id = serializers.CharField()
    reason = serializers.CharField()
    target = serializers.CharField(allow_null=True)
    evidence = serializers.DictField(allow_null=True)
    reported_on = serializers.DateTimeField()


class SourceDifferenceSerializer(serializers.Serializer):
    object_id = serializers.CharField()
    object_label = serializers.CharField(allow_null=True)
    object_kind = serializers.CharField(allow_null=True)
    field = serializers.CharField()
    source = serializers.CharField()
    source_value = serializers.CharField(allow_null=True)
    suggested_value = serializers.CharField(allow_null=True)
    reference_value = serializers.CharField(allow_null=True)
    value_label = serializers.CharField(allow_null=True)


class SourceDifferenceReportSerializer(serializers.Serializer):
    reported_on = serializers.DateTimeField()
    count = serializers.IntegerField(help_text="Differences of the report, whatever the filters.")


class SourceDifferencesResultSerializer(serializers.Serializer):
    object_type = serializers.CharField()
    count = serializers.IntegerField()


SourceDifferencesPageSerializer = paginated_serializer(
    "SourceDifferencesPageSerializer",
    SourceDifferenceSerializer,
    report=SourceDifferenceReportSerializer(allow_null=True, help_text="Null when no report was ever received."),
)
