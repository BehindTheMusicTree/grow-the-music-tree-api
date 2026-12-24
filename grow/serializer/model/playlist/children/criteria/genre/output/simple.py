from drf_spectacular.utils import extend_schema_serializer
from rest_framework import serializers

from grow.genre_music.summary import GenrePlaylistSummaryFieldsMixin
from grow.serializer.model.playlist.children.criteria.output.simple import CriteriaPlaylistSimpleSerializer
from grow.serializer.schema.genre_counts import GenreCountsByScopeSerializer, GenreTreeCatalogueSerializer

SUMMARY_FIELDS = ["genre_only_tracks_count", "genre_and_subgenres_tracks_count", "catalogue"]


@extend_schema_serializer(deprecate_fields=["parent", "root"])
class GenrePlaylistSimpleSerializer(GenrePlaylistSummaryFieldsMixin, CriteriaPlaylistSimpleSerializer):
    tracks_count = serializers.SerializerMethodField()
    genre_only_tracks_count = serializers.SerializerMethodField()
    genre_and_subgenres_tracks_count = serializers.SerializerMethodField()
    catalogue = serializers.SerializerMethodField()

    class Meta(CriteriaPlaylistSimpleSerializer.Meta):
        fields = [*CriteriaPlaylistSimpleSerializer.Meta.fields, *SUMMARY_FIELDS]
