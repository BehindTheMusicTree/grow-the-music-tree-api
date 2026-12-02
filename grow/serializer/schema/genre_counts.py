from rest_framework import serializers

# `global` is a Python keyword, so the class is built from a dict instead of a class body.
GenreCountsByScopeSerializer = type(
    "GenreCountsByScopeSerializer",
    (serializers.Serializer,),
    {
        "__doc__": "Track counts per scope: global and regional on the global tree, only `all` elsewhere.",
        "global": serializers.IntegerField(required=False),
        "regional": serializers.IntegerField(required=False),
        "all": serializers.IntegerField(),
    },
)


class GenreTreeCatalogueSerializer(serializers.Serializer):
    genre_only_tracks_count = serializers.IntegerField()
    genre_and_subgenres_tracks_count = GenreCountsByScopeSerializer()
