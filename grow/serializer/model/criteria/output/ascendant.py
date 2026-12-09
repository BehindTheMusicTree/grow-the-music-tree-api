from rest_framework import serializers

from grow.serializer.model.criteria.output.minimum import CriteriaMinimumSerializer


class CriteriaAscendantSerializer(serializers.Serializer):
    ascendant = CriteriaMinimumSerializer()
    degree = serializers.IntegerField()
