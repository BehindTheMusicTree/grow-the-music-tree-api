from functools import cached_property

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from grow.genre_graph.lineage import genre_children, genre_lineage
from grow.genre_music.summary import genre_playlist_summaries
from grow.model.criteria.Fields import Fields as ModelFields
from grow.serializer.model.criteria.output.ascendant import CriteriaAscendantSerializer
from grow.serializer.model.criteria.output.detailed import CriteriaDetailedSerializer
from grow.serializer.model.criteria.output.relative import GenreRelativeSerializer, is_overview
from grow.serializer.model.playlist.children.criteria.output.minimum import CriteriaPlaylistMinimumSerializer
from grow.serializer.schema.genre import GenreCataloguePlaylistSerializer, GenreTreeCatalogueSerializer


class GenreAncestorEdgeSerializer(serializers.Serializer):
    parent_uuid = serializers.UUIDField()
    child_uuid = serializers.UUIDField()


class GenreDetailedSerializer(CriteriaDetailedSerializer):
    """`children` and `ascendants` follow every classification parent of the published genre graph, not only the
    display `parent`: a regional overview lists the subgenres whose display parent is elsewhere."""

    ascendants = serializers.SerializerMethodField()
    ancestor_edges = serializers.SerializerMethodField(
        help_text="Unique direct links in the ancestry, from parent to child. Empty for a root; order is not significant."
    )
    parent = GenreRelativeSerializer(allow_null=True, read_only=True)
    children = serializers.SerializerMethodField()
    is_overview = serializers.SerializerMethodField()
    catalogue = serializers.SerializerMethodField()
    criteria_playlist = serializers.SerializerMethodField()
    tracks_count = serializers.SerializerMethodField()

    @cached_property
    def summary(self):
        playlist_id = self.instance.criteria_playlist.pk
        return genre_playlist_summaries({playlist_id})[playlist_id]

    @cached_property
    def lineage(self):
        return genre_lineage(self.instance.pk, using=self.instance._state.db or "default")

    @classmethod
    def setup_queryset(cls, queryset, prefix=""):
        return (
            super()
            .setup_queryset(queryset, prefix)
            .select_related(f"{prefix}graph_node", f"{prefix}{ModelFields.PARENT}__graph_node")
        )

    @classmethod
    def children_prefetches(cls, _prefix=""):
        return []

    def get_is_overview(self, instance) -> bool:
        return is_overview(instance)

    @extend_schema_field(CriteriaAscendantSerializer(many=True))
    def get_ascendants(self, _instance):
        return [
            {"ascendant": {"uuid": uuid, "name": name}, "degree": degree}
            for uuid, name, degree in self.lineage.ascendants
        ]

    @extend_schema_field(GenreAncestorEdgeSerializer(many=True))
    def get_ancestor_edges(self, _instance):
        return [{"parent_uuid": parent, "child_uuid": child} for parent, child in self.lineage.edges]

    @extend_schema_field(GenreRelativeSerializer(many=True))
    def get_children(self, instance):
        children = genre_children(instance.pk, using=instance._state.db or "default").select_related("graph_node")
        return GenreRelativeSerializer(children, many=True, context=self.context).data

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
        fields = [*CriteriaDetailedSerializer.Meta.fields, "is_overview", "ancestor_edges", "catalogue"]
