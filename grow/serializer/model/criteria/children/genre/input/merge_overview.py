from rest_framework import serializers


class GenreMergeOverviewSerializer(serializers.Serializer):
    target = serializers.UUIDField()
