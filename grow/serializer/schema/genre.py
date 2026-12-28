from rest_framework import serializers

from grow.serializer.model.song.output.detailed import SongDetailedSerializer


class GenreLinkSuggestionSerializer(SongDetailedSerializer):
    shared_artists = serializers.IntegerField(help_text="Artists the song shares with the genre's songs.")

    class Meta(SongDetailedSerializer.Meta):
        fields = [*SongDetailedSerializer.Meta.fields, "shared_artists"]


class GenreAliasConflictSerializer(serializers.Serializer):
    detail = serializers.CharField()
    paths = serializers.ListField(child=serializers.ListField(child=serializers.CharField()))


class GenreAliasCountsSerializer(serializers.Serializer):
    songs = serializers.IntegerField()
    essential_songs = serializers.IntegerField()
    children = serializers.IntegerField()


class GenreOverviewMergeRowCountSerializer(serializers.Serializer):
    list_name = serializers.CharField()
    count = serializers.IntegerField()


class GenreOverviewMergeBlockingRowSerializer(serializers.Serializer):
    list_name = serializers.CharField()
    uuid = serializers.UUIDField()


class GenreOverviewMergeCountsSerializer(GenreAliasCountsSerializer):
    moved_rows = GenreOverviewMergeRowCountSerializer(many=True)
    blocking_rows = GenreOverviewMergeBlockingRowSerializer(
        many=True, help_text="Curation rows that must be removed before the merge."
    )
