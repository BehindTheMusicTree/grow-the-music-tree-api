from drf_spectacular.utils import extend_schema_serializer
from rest_framework import serializers

from grow.genre_music.summary import GenrePlaylistSummaryFieldsMixin
from grow.serializer.model.criteria.output.minimum import CriteriaMinimumSerializer
from grow.serializer.model.criteria.output.simple import GraphClassificationMixin
from grow.serializer.model.playlist.children.criteria.genre.output.simple import SUMMARY_FIELDS
from grow.serializer.model.playlist.children.criteria.output.detailed import CriteriaPlaylistDetailedSerializer


class GenrePlaylistCriteriaSerializer(GraphClassificationMixin, CriteriaMinimumSerializer):  # type: ignore[misc,valid-type]
    class Meta(CriteriaMinimumSerializer.Meta):  # type: ignore[name-defined]
        fields = [  # type: ignore[name-defined]
            *CriteriaMinimumSerializer.Meta.fields,  # type: ignore[name-defined]
            "classification_parents",
            "classification_root",
        ]


@extend_schema_serializer(deprecate_fields=["parent", "root"])
class GenrePlaylistDetailedSerializer(GenrePlaylistSummaryFieldsMixin, CriteriaPlaylistDetailedSerializer):
    criteria = GenrePlaylistCriteriaSerializer(allow_null=True)
    tracks_count = serializers.SerializerMethodField()
    genre_only_tracks_count = serializers.SerializerMethodField()
    genre_and_subgenres_tracks_count = serializers.SerializerMethodField()
    catalogue = serializers.SerializerMethodField()

    class Meta(CriteriaPlaylistDetailedSerializer.Meta):
        fields = [*CriteriaPlaylistDetailedSerializer.Meta.fields, *SUMMARY_FIELDS]

    def to_representation(self, instance):
        # The summary carries the classification of `criteria`, serialized before the summary fields.
        self._summary(instance)
        return super().to_representation(instance)
