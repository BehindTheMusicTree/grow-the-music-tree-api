from rest_framework import serializers

from grow.serializer.model.criteria.output.minimum import CriteriaMinimumSerializer


def is_overview(criteria) -> bool:
    """Overviews only come from the reference graph: a genre without a graph node is never one."""
    return criteria.graph_node is not None and criteria.graph_node.is_overview


# Callers load `graph_node` with the relative (select_related), or each one costs a query.
class GenreRelativeSerializer(CriteriaMinimumSerializer):  # type: ignore[misc,valid-type]
    """A genre's parent or child, flagged when it is a regional overview."""

    is_overview = serializers.SerializerMethodField()

    def get_is_overview(self, instance) -> bool:
        return is_overview(instance)

    class Meta(CriteriaMinimumSerializer.Meta):  # type: ignore[name-defined]
        fields = [*CriteriaMinimumSerializer.Meta.fields, "is_overview"]  # type: ignore[name-defined]
