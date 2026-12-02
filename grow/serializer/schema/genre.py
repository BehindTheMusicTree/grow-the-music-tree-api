from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from the_music_tree_genre_kit.criteria.CriteriaSide import CriteriaSide

from grow.openapi.documents import component_ref
from grow.serializer.model.criteria.output.simple import CriteriaSimpleSerializer
from grow.serializer.model.playlist.children.criteria.genre.output.simple import GenrePlaylistSimpleSerializer
from grow.serializer.model.playlist.children.criteria.output.minimum import CriteriaPlaylistMinimumSerializer
from grow.serializer.model.song.output.without_playlists import SongWithoutPlaylistsSerializer
from grow.serializer.schema.genre_counts import GenreCountsByScopeSerializer, GenreTreeCatalogueSerializer


@extend_schema_field({"type": "array", "items": component_ref("GenreTreeNode")})
class GenreTreeChildrenField(serializers.ListField):
    pass


class GenreTreeNodeSerializer(serializers.Serializer):
    name = serializers.CharField()
    side = serializers.ChoiceField(choices=CriteriaSide.choices, allow_null=True)
    id = serializers.CharField(allow_null=True, required=False, help_text="Wikidata id; genres only.")
    primary_parents = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        help_text="Additional primary parents; present only if non-empty.",
    )
    secondary_parents = serializers.ListField(
        child=serializers.CharField(), required=False, help_text="Secondary parents; present only if non-empty."
    )
    children = GenreTreeChildrenField(child=serializers.DictField())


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


class GenrePlaylistTreeCriteriaSerializer(CriteriaSimpleSerializer):
    """The tree rows are built from `.values()` and leave out the genre summary, a long text."""

    class Meta(CriteriaSimpleSerializer.Meta):  # type: ignore[name-defined]
        fields = [field for field in CriteriaSimpleSerializer.Meta.fields if field != "summary"]  # type: ignore[name-defined]


class GenrePlaylistTreeRowSerializer(GenrePlaylistSimpleSerializer):
    """`genre-playlists/tree/` rows are built from `.values()`: counts the list serializer lacks, no `views_count` with `artist`."""

    criteria = GenrePlaylistTreeCriteriaSerializer(allow_null=True)
    songs_count = serializers.IntegerField()
    views_count = serializers.IntegerField(required=False)

    class Meta(GenrePlaylistSimpleSerializer.Meta):
        fields = [*GenrePlaylistSimpleSerializer.Meta.fields, "songs_count"]
