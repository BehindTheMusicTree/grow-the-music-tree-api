from rest_framework import serializers

from grow.genre_music.summary import GenrePlaylistSummaryFieldsMixin
from grow.serializer.model.playlist.children.criteria.genre.output.simple import SUMMARY_FIELDS
from grow.serializer.model.playlist.children.criteria.output.detailed import CriteriaPlaylistDetailedSerializer


class GenrePlaylistDetailedSerializer(GenrePlaylistSummaryFieldsMixin, CriteriaPlaylistDetailedSerializer):
    tracks_count = serializers.SerializerMethodField()
    genre_only_tracks_count = serializers.SerializerMethodField()
    genre_and_subgenres_tracks_count = serializers.SerializerMethodField()
    catalogue = serializers.SerializerMethodField()

    class Meta(CriteriaPlaylistDetailedSerializer.Meta):
        fields = [*CriteriaPlaylistDetailedSerializer.Meta.fields, *SUMMARY_FIELDS]
