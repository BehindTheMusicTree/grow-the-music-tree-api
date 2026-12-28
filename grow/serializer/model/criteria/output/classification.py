from rest_framework import serializers

from grow.genre_graph.models import ClassificationEdgeType
from grow.serializer.model.criteria.output.minimum import CriteriaMinimumSerializer


class ClassificationParentSerializer(CriteriaMinimumSerializer):  # type: ignore[misc,valid-type]
    type = serializers.ChoiceField(choices=ClassificationEdgeType.choices)

    class Meta(CriteriaMinimumSerializer.Meta):  # type: ignore[name-defined]
        fields = [*CriteriaMinimumSerializer.Meta.fields, "type"]  # type: ignore[name-defined]
