from typing import override

from django.db.models import Prefetch
from drf_spectacular.utils import extend_schema_field, extend_schema_serializer
from rest_framework import serializers
from the_music_tree_genre_kit.criteria.CriteriaSide import CriteriaSide
from the_music_tree_genre_kit.genre_graph.storage import effective_attributions

from grow.genre_graph.models import ClassificationEdgeType
from grow.genre_graph.service import DATASET_KEY
from grow.serializer.model.criteria.output.minimum import CriteriaMinimumSerializer
from grow.serializer.model.song.output.without_playlists import SongWithoutPlaylistsSerializer
from grow.serializer.schema.common import paginated_serializer


class SelectionScopeQuery(serializers.Serializer):
    genre = serializers.CharField(help_text="A genre UUID or the literal genreless.")
    artist = serializers.UUIDField(required=False)
    coverage = serializers.ChoiceField(choices=["genre_only", "genre_and_subgenres"], required=False)
    subgenres = serializers.ChoiceField(
        choices=["restricted", "extended", "expressions", "global", "regional", "all"], required=False
    )


class GroupedSelectionQuery(serializers.Serializer):
    artist = serializers.UUIDField(required=False)


class SelectionSongsQuery(SelectionScopeQuery):
    playable = serializers.BooleanField(required=False)
    playable_first = serializers.BooleanField(required=False)
    ordering = serializers.ChoiceField(choices=["title", "-title", "albumYear", "-albumYear"], required=False)
    cursor = serializers.CharField(required=False)
    page_size = serializers.IntegerField(min_value=1, required=False)
    with_total = serializers.BooleanField(required=False)


class SelectionSongSerializer(SongWithoutPlaylistsSerializer):
    genre = serializers.SerializerMethodField()

    @classmethod
    @override
    def setup_queryset(cls, queryset, prefix=""):
        return queryset.select_related(f"{prefix}album").prefetch_related(
            f"{prefix}artists",
            Prefetch(
                f"{prefix}graph_attributions",
                queryset=effective_attributions(key=DATASET_KEY).select_related("node__grow_criteria"),
                to_attr="selection_attributions",
            ),
        )

    @extend_schema_field(CriteriaMinimumSerializer(allow_null=True))
    def get_genre(self, song):
        if not song.selection_attributions:
            return None
        criteria = getattr(song.selection_attributions[0].node, "grow_criteria", None)
        if criteria is None:
            return None
        return CriteriaMinimumSerializer(criteria, context=self.context).data


SelectionSongPageSerializer = paginated_serializer(
    "SelectionSongPageSerializer",
    SelectionSongSerializer,
    overall_total=serializers.IntegerField(allow_null=True),
    page=serializers.IntegerField(allow_null=True),
    total_pages=serializers.IntegerField(allow_null=True),
)


class SelectionCountSerializer(serializers.Serializer):
    genre_id = serializers.UUIDField(allow_null=True)
    catalogue_count = serializers.IntegerField()
    playable_count = serializers.IntegerField()


class GroupedSelectionCountSerializer(serializers.Serializer):
    results = SelectionCountSerializer(many=True)


@extend_schema_serializer(deprecate_fields=["display_parent_id", "root_id"])
class SelectionTreeNodeSerializer(serializers.Serializer):
    uuid = serializers.UUIDField()
    name = serializers.CharField()
    tree_name = serializers.CharField()
    display_parent_id = serializers.UUIDField(allow_null=True)
    root_id = serializers.UUIDField(allow_null=True)
    classification_root_id = serializers.UUIDField(allow_null=True)
    scene = serializers.CharField(allow_null=True)
    is_unaccepted_root = serializers.BooleanField()
    tmt_id = serializers.CharField(allow_null=True)
    side = serializers.ChoiceField(choices=CriteriaSide.choices, allow_null=True)
    is_umbrella = serializers.BooleanField()
    wikidata_id = serializers.CharField(allow_null=True)
    views_count = serializers.IntegerField(min_value=0)


class SelectionTreeEdgeSerializer(serializers.Serializer):
    parent_id = serializers.UUIDField()
    child_id = serializers.UUIDField()
    type = serializers.ChoiceField(choices=ClassificationEdgeType.choices, allow_null=True)


class SelectionTreeSerializer(serializers.Serializer):
    revision = serializers.UUIDField()
    nodes = SelectionTreeNodeSerializer(many=True)
    edges = SelectionTreeEdgeSerializer(many=True)
