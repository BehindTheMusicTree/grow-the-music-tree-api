from drf_spectacular.utils import extend_schema_field, extend_schema_serializer
from rest_framework import serializers
from the_music_tree_genre_kit.criteria.CriteriaSide import CriteriaSide

from grow.openapi.documents import component_ref
from grow.serializer.model.criteria.output.simple import CriteriaSimpleSerializer
from grow.serializer.model.playlist.children.criteria.genre.output.simple import GenrePlaylistSimpleSerializer
from grow.serializer.model.playlist.children.criteria.output.minimum import CriteriaPlaylistMinimumSerializer
from grow.serializer.model.song.output.without_playlists import SongWithoutPlaylistsSerializer
from grow.serializer.schema.genre_counts import GenreCountsByScopeSerializer, GenreTreeCatalogueSerializer


class GenreLinkSuggestionSerializer(SongWithoutPlaylistsSerializer):
    shared_artists = serializers.IntegerField(help_text="Artists the song shares with the genre's songs.")

    class Meta(SongWithoutPlaylistsSerializer.Meta):
        fields = [*SongWithoutPlaylistsSerializer.Meta.fields, "shared_artists"]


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


class GenreCataloguePlaylistSerializer(CriteriaPlaylistMinimumSerializer):
    name = serializers.CharField()
    genre_only_tracks_count = serializers.IntegerField()
    genre_and_subgenres_tracks_count = GenreCountsByScopeSerializer()

    class Meta(CriteriaPlaylistMinimumSerializer.Meta):  # type: ignore[name-defined]
        fields = [
            *CriteriaPlaylistMinimumSerializer.Meta.fields,  # type: ignore[attr-defined]
            "genre_only_tracks_count",
            "genre_and_subgenres_tracks_count",
        ]


@extend_schema_serializer(deprecate_fields=["parent", "primary_parents"])
class GenrePlaylistTreeCriteriaSerializer(CriteriaSimpleSerializer):
    """The tree rows are built from `.values()`, without the summary (long text) or the classification (`genres/tree/`)."""

    class Meta(CriteriaSimpleSerializer.Meta):  # type: ignore[name-defined]
        fields = [
            field
            for field in CriteriaSimpleSerializer.Meta.fields  # type: ignore[name-defined]
            if field not in {"summary", "classification_parents", "classification_root"}
        ]


@extend_schema_serializer(deprecate_fields=["parent", "root"])
class GenrePlaylistTreeRowSerializer(GenrePlaylistSimpleSerializer):
    """`genre-playlists/tree/` rows are built from `.values()`: counts the list serializer lacks, no `views_count` with `artist`."""

    criteria = GenrePlaylistTreeCriteriaSerializer(allow_null=True)
    songs_count = serializers.IntegerField()
    views_count = serializers.IntegerField(required=False)

    class Meta(GenrePlaylistSimpleSerializer.Meta):
        fields = [*GenrePlaylistSimpleSerializer.Meta.fields, "songs_count"]
