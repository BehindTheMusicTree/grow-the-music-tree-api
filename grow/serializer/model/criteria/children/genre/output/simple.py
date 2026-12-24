from drf_spectacular.utils import extend_schema_serializer
from rest_framework import serializers
from the_music_tree_genre_kit.serializer.model.criteria.output.simple import build_criteria_simple_serializer

from grow.model.criteria.children.genre.Genre import Genre
from grow.serializer.model.criteria.output.minimum import CriteriaMinimumSerializer
from grow.serializer.model.criteria.output.simple import CriteriaSimpleSerializer, GraphPrimaryParentsMixin

# Built for `Genre`, not `Criteria`: `side` is then read from the row itself rather than a per-row `genre` lookup.
_GenreBaseSimpleSerializer = build_criteria_simple_serializer(Genre)


# `has_name_conflict` is out of the schema but still sent: clients that require the field run until they are bumped (#885).
@extend_schema_serializer(exclude_fields=("has_name_conflict",), deprecate_fields=["parent", "primary_parents"])
class GenreSimpleSerializer(GraphPrimaryParentsMixin, _GenreBaseSimpleSerializer):  # type: ignore[valid-type,misc]
    parent = CriteriaMinimumSerializer(allow_null=True)
    # Assigned by the graph import only: a read-only field keeps it out of the writable genre payload.
    tmt_id = serializers.CharField(read_only=True, allow_null=True)

    @classmethod
    def setup_queryset(cls, queryset, prefix=""):
        return CriteriaSimpleSerializer.setup_queryset(queryset, prefix)

    class Meta(_GenreBaseSimpleSerializer.Meta):  # type: ignore[name-defined]
        fields = [
            *_GenreBaseSimpleSerializer.Meta.fields,
            "primary_parents",
            "classification_parents",
            "classification_root",
            "wikidata_id",
            "tmt_id",
            "has_name_conflict",
            "is_unaccepted_root",
            "is_umbrella",
            "scene",
        ]  # type: ignore[name-defined]
