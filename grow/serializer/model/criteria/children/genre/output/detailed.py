from functools import cached_property

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from grow.genre_graph.lineage import genre_ascendants, genre_children
from grow.genre_music.summary import genre_playlist_summaries
from grow.serializer.model.criteria.output.detailed import CriteriaDetailedSerializer
from grow.serializer.model.criteria.output.minimum import CriteriaMinimumSerializer
from grow.serializer.model.criteria_lineage_rel.without_descendant import (
    CriteriaLineageRelWithoutDescendantSerializer,
)
from grow.serializer.model.playlist.children.criteria.output.minimum import CriteriaPlaylistMinimumSerializer
from grow.serializer.schema.genre import GenreCataloguePlaylistSerializer, GenreTreeCatalogueSerializer


class GenreDetailedSerializer(CriteriaDetailedSerializer):
    """`children` and `ascendants` follow every classification parent of the published genre graph, not only the
    display `parent`: a regional overview lists the subgenres whose display parent is elsewhere."""

    ascendants = serializers.SerializerMethodField()
    children = serializers.SerializerMethodField()
    catalogue = serializers.SerializerMethodField()
    criteria_playlist = serializers.SerializerMethodField()
    tracks_count = serializers.SerializerMethodField()

    @cached_property
    def summary(self):
        playlist_id = self.instance.criteria_playlist.pk
        return genre_playlist_summaries({playlist_id})[playlist_id]

    @classmethod
    def lineage_prefetches(cls, _prefix=""):
        return []

    @extend_schema_field(CriteriaLineageRelWithoutDescendantSerializer(many=True))
    def get_ascendants(self, instance):
        return [
            {"ascendant": {"uuid": uuid, "name": name}, "degree": degree}
            for uuid, name, degree in genre_ascendants(instance.pk, using=instance._state.db or "default")
        ]

    @extend_schema_field(CriteriaMinimumSerializer(many=True))
    def get_children(self, instance):
        return CriteriaMinimumSerializer(
            genre_children(instance.pk, using=instance._state.db or "default"), many=True, context=self.context
        ).data

    @extend_schema_field(GenreTreeCatalogueSerializer)
    def get_catalogue(self, instance):
        return self.summary["catalogue"]

    @extend_schema_field(serializers.IntegerField())
    def get_tracks_count(self, instance):
        scopes = self.summary["catalogue"]["genre_and_subgenres_tracks_count"]
        return scopes.get("global", scopes["all"])

    @extend_schema_field(GenreCataloguePlaylistSerializer)
    def get_criteria_playlist(self, instance):
        identity = CriteriaPlaylistMinimumSerializer(instance.criteria_playlist, context=self.context).data
        return {
            **identity,
            "genre_only_tracks_count": self.summary["genre_only_tracks_count"],
            "genre_and_subgenres_tracks_count": self.summary["genre_and_subgenres_tracks_count"],
        }

    class Meta(CriteriaDetailedSerializer.Meta):
        fields = [*CriteriaDetailedSerializer.Meta.fields, "catalogue"]
