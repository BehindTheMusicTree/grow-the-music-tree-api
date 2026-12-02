from rest_framework import serializers

from grow.genre_graph.closure import serialized_parents
from grow.genre_music.summary import SELECTIONS_CONTEXT_KEY, GenrePlaylistSummaryFieldsMixin
from grow.serializer.model.playlist.children.criteria.output.simple import CriteriaPlaylistSimpleSerializer
from grow.serializer.schema.genre_counts import GenreCountsByScopeSerializer, GenreTreeCatalogueSerializer

SUMMARY_FIELDS = ["genre_only_tracks_count", "genre_and_subgenres_tracks_count", "catalogue"]


class GenrePlaylistSimpleSerializer(GenrePlaylistSummaryFieldsMixin, CriteriaPlaylistSimpleSerializer):
    tracks_count = serializers.SerializerMethodField()
    genre_only_tracks_count = serializers.SerializerMethodField()
    genre_and_subgenres_tracks_count = serializers.SerializerMethodField()
    catalogue = serializers.SerializerMethodField()

    class Meta(CriteriaPlaylistSimpleSerializer.Meta):
        fields = [*CriteriaPlaylistSimpleSerializer.Meta.fields, *SUMMARY_FIELDS]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if data["criteria"] is not None:
            # The kit serializes the legacy parent links; genre parents are the graph's, as in the tree.
            data["criteria"]["primary_parents"] = serialized_parents(
                self.context[SELECTIONS_CONTEXT_KEY], instance.criteria_id
            )
            data["criteria"]["secondary_parents"] = []
        return data
