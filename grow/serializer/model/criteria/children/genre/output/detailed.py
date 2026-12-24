from functools import cached_property

from django.contrib.postgres.expressions import ArraySubquery
from django.db.models import OuterRef
from django.db.models.functions import JSONObject
from drf_spectacular.utils import extend_schema_field, extend_schema_serializer
from rest_framework import serializers

from grow.genre_graph.lineage import genre_children, genre_lineage
from grow.genre_graph.models import GenreLocation, GenreRegion
from grow.genre_graph.parents import ClassificationLinks
from grow.genre_music.summary import LOADED_CONTEXT_KEY, context_links, summaries_and_links
from grow.model.criteria.Fields import Fields as ModelFields
from grow.serializer.model.criteria.output.ascendant import CriteriaAscendantSerializer
from grow.serializer.model.criteria.output.detailed import CriteriaDetailedSerializer
from grow.serializer.model.criteria.output.relative import GenreRelativeSerializer, is_overview
from grow.serializer.model.criteria.output.simple import GraphClassificationMixin
from grow.serializer.model.playlist.children.criteria.output.minimum import CriteriaPlaylistMinimumSerializer
from grow.serializer.schema.genre import GenreCataloguePlaylistSerializer, GenreTreeCatalogueSerializer


class GenreAncestorEdgeSerializer(serializers.Serializer):
    parent_uuid = serializers.UUIDField()
    child_uuid = serializers.UUIDField()


class GenreLocationSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=GenreLocation.KINDS)
    place_id = serializers.CharField(help_text="Place identifier; it may be absent from the region map.")
    sources = serializers.ListField(child=serializers.CharField())


class GenreRegionSerializer(serializers.Serializer):
    uuid = serializers.UUIDField()
    name = serializers.CharField()
    is_inherited = serializers.BooleanField(help_text="False when the genre has its own membership of the region.")


@extend_schema_serializer(deprecate_fields=["parent", "root"])
class GenreDetailedSerializer(GraphClassificationMixin, CriteriaDetailedSerializer):
    """`children` and `ascendants` follow every classification parent of the published genre graph, not only the
    display `parent`: a regional overview lists the subgenres whose display parent is elsewhere."""

    ascendants = serializers.SerializerMethodField()
    ancestor_edges = serializers.SerializerMethodField(
        help_text="Unique direct links in the ancestry, from parent to child. Empty for a root; order is not significant."
    )
    parent = GenreRelativeSerializer(allow_null=True, read_only=True)
    children = serializers.SerializerMethodField()
    is_overview = serializers.SerializerMethodField()
    locations = serializers.SerializerMethodField(
        help_text="The genre's own geographic facts in the last published graph, sorted by (kind, placeId). "
        "Never those of a parent."
    )
    regions = serializers.SerializerMethodField(
        help_text="Regions the genre belongs to in the last published graph, its own or else inherited from its "
        "parents, sorted by (name, uuid). Empty for a global genre or a region overview."
    )
    catalogue = serializers.SerializerMethodField()
    criteria_playlist = serializers.SerializerMethodField()
    tracks_count = serializers.SerializerMethodField()

    @cached_property
    def summary(self):
        playlist_id = self.instance.criteria_playlist.pk
        # The classification of the genre comes with its summary, in one statement.
        summaries, links, genres = summaries_and_links({playlist_id})
        context_links(self.context).update(links)
        self.context.setdefault(LOADED_CONTEXT_KEY, set()).update(genres)
        return summaries[playlist_id]

    def _links(self, instance) -> ClassificationLinks:
        _ = self.summary
        return context_links(self.context)

    @cached_property
    def lineage(self):
        return genre_lineage(self.instance.pk, using=self.instance._state.db or "default")

    @classmethod
    def setup_queryset(cls, queryset, prefix=""):
        locations = GenreLocation.objects.filter(genre=OuterRef("pk")).order_by("kind", "place_id")
        regions = GenreRegion.objects.filter(genre=OuterRef("pk")).order_by("region___name", "region_id")
        return (
            super()
            .setup_queryset(queryset, prefix)
            .select_related(f"{prefix}graph_node", f"{prefix}{ModelFields.PARENT}__graph_node")
            .annotate(
                location_rows=ArraySubquery(
                    locations.values(json=JSONObject(kind="kind", place_id="place_id", sources="sources"))
                ),
                region_rows=ArraySubquery(
                    regions.values(json=JSONObject(uuid="region_id", name="region___name", is_inherited="is_inherited"))
                ),
            )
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

    @extend_schema_field(GenreLocationSerializer(many=True))
    def get_locations(self, instance):
        return instance.location_rows

    @extend_schema_field(GenreRegionSerializer(many=True))
    def get_regions(self, instance):
        return instance.region_rows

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
        fields = [
            *CriteriaDetailedSerializer.Meta.fields,
            "classification_parents",
            "classification_root",
            "is_overview",
            "ancestor_edges",
            "locations",
            "regions",
            "catalogue",
        ]
