from rest_framework import serializers
from the_music_tree_genre_kit.criteria.CriteriaTreeName import CriteriaTreeName

from grow.search.query import SearchQuerySerializer, search_limit

SEARCH_LIMIT_DEFAULT = 8
SEARCH_LIMIT_MAX = 25


class GenreSearchQuerySerializer(SearchQuerySerializer):
    limit = search_limit(SEARCH_LIMIT_DEFAULT, SEARCH_LIMIT_MAX)
    tree_name = serializers.ChoiceField(choices=CriteriaTreeName.choices, required=False, default=None)


class GenreSearchClassificationRootSerializer(serializers.Serializer):
    uuid = serializers.UUIDField()
    name = serializers.CharField()


class GenreSearchResultSerializer(serializers.Serializer):
    """Built from `GenreManager.search` rows. `classification_root` tells apart same-named genres and places the hit in
    the tree."""

    uuid = serializers.UUIDField()
    name = serializers.CharField()
    wikidata_id = serializers.CharField(allow_null=True)
    tmt_id = serializers.CharField(allow_null=True)
    tree_name = serializers.CharField()
    is_umbrella = serializers.BooleanField()
    classification_root = GenreSearchClassificationRootSerializer(allow_null=True)
    views_count = serializers.IntegerField()
