from rest_framework import serializers

from grow.serializer.schema.common import ImportRunCreateRequestSerializer
from grow.serializer.schema.genre_counts import GenreCountsByScopeSerializer


class ArtistImportRunCreateRequestSerializer(ImportRunCreateRequestSerializer):
    expected_parts = serializers.DictField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        help_text='Required only for artists recovery: {"artists": <number of parts>}.',
    )


class GenreScopedCountsSerializer(serializers.Serializer):
    genre_only_tracks_count = serializers.IntegerField()
    genre_and_subgenres_tracks_count = GenreCountsByScopeSerializer()


class ArtistGenreCountSerializer(serializers.Serializer):
    genre = serializers.UUIDField(allow_null=True, help_text="Null for the artist's songs without a genre.")
    songs_count = serializers.IntegerField(help_text="The artist's catalogue songs in the genre and its subgenres.")
    catalogue = GenreScopedCountsSerializer()
