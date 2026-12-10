from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from the_music_tree_api_kit.serializer.AppInputSerializer import AppInputSerializer
from the_music_tree_api_kit.serializer.EagerLoadingMixin import EagerLoadingMixin
from the_music_tree_api_kit.serializer.field.AppCharField import AppCharField
from the_music_tree_genre_kit.serializer.model.criteria.output.side import CriteriaSideSerializerMixin
from the_music_tree_genre_kit.track.Fields import Fields as TrackFields

from grow.genre_graph.lineage import criteria_ascendants
from grow.model.criteria.Criteria import Criteria
from grow.model.criteria.Fields import Fields as ModelFields
from grow.serializer.model.criteria.output.ascendant import CriteriaAscendantSerializer
from grow.serializer.model.criteria.output.minimum import CriteriaMinimumSerializer
from grow.serializer.model.playlist.children.criteria.output.minimum import CriteriaPlaylistMinimumSerializer

from .CriteriaOutputFieldKey import CriteriaOutputFieldKey
from .essential_songs import CriteriaEssentialSongsSerializerMixin, essential_song_rows_prefetch


class WikidataIdSerializerMixin(serializers.Serializer):
    wikidata_id = serializers.SerializerMethodField()
    tmt_id = serializers.CharField(read_only=True, allow_null=True)

    def get_wikidata_id(self, obj) -> str | None:
        # `wikidata_id` lives on the `Genre` subtype; `obj` may be the base `Criteria` row, and a tag has no genre.
        genre = getattr(obj, "genre", None)
        return genre.wikidata_id if genre else None


class CriteriaRootSerializer(WikidataIdSerializerMixin, CriteriaMinimumSerializer):  # type: ignore[misc,valid-type]
    # The panel colors a genre from its root's Wikidata id, which the minimum serializer does not carry.
    class Meta(CriteriaMinimumSerializer.Meta):  # type: ignore[name-defined]
        fields = [  # type: ignore[name-defined]
            *CriteriaMinimumSerializer.Meta.fields,  # type: ignore[name-defined]
            CriteriaOutputFieldKey.WIKIDATA_ID.value,
            CriteriaOutputFieldKey.TMT_ID.value,
        ]


class CriteriaDetailedSerializer(
    WikidataIdSerializerMixin,
    EagerLoadingMixin,
    CriteriaSideSerializerMixin,
    CriteriaEssentialSongsSerializerMixin,
    AppInputSerializer,
    serializers.ModelSerializer,
):
    tracks_count = serializers.IntegerField()
    parent = CriteriaMinimumSerializer(allow_null=True, read_only=True)
    ascendants = serializers.SerializerMethodField()
    root = CriteriaRootSerializer()  # type: ignore
    children = CriteriaMinimumSerializer(many=True)
    criteria_playlist = CriteriaPlaylistMinimumSerializer()
    name = AppCharField(source=ModelFields.NAME_INTERNAL)

    @classmethod
    def setup_queryset(cls, queryset, prefix=""):
        queryset = queryset.select_related(
            f"{prefix}{ModelFields.PARENT}",
            f"{prefix}{ModelFields.ROOT}",
            f"{prefix}{ModelFields.ROOT}__{TrackFields.GENRE}",
        )
        queryset = CriteriaPlaylistMinimumSerializer.setup_queryset(
            queryset, prefix=f"{prefix}{ModelFields.CRITERIA_PLAYLIST}__"
        )
        return queryset.prefetch_related(
            *cls.children_prefetches(prefix),
            essential_song_rows_prefetch(f"{prefix}{TrackFields.GENRE}"),
        )

    @classmethod
    def children_prefetches(cls, prefix=""):
        return [f"{prefix}{ModelFields.CHILDREN}"]

    @extend_schema_field(CriteriaAscendantSerializer(many=True))
    def get_ascendants(self, instance):
        rows = criteria_ascendants(instance.pk, using=instance._state.db or "default")
        return [{"ascendant": {"uuid": uuid, "name": name}, "degree": degree} for uuid, name, degree in rows]

    class Meta:
        model = Criteria
        fields = [
            CriteriaOutputFieldKey.UUID.value,
            CriteriaOutputFieldKey.NAME.value,
            CriteriaOutputFieldKey.WIKIDATA_ID.value,
            CriteriaOutputFieldKey.TMT_ID.value,
            CriteriaOutputFieldKey.SUMMARY.value,
            CriteriaOutputFieldKey.PARENT.value,
            CriteriaOutputFieldKey.ASCENDANTS.value,
            CriteriaOutputFieldKey.ROOT.value,
            CriteriaOutputFieldKey.CHILDREN.value,
            CriteriaOutputFieldKey.CRITERIA_PLAYLIST.value,
            CriteriaOutputFieldKey.TRACKS_COUNT_PUBLIC.value,
            CriteriaOutputFieldKey.SIDE.value,
            CriteriaOutputFieldKey.ESSENTIAL_SONGS.value,
            CriteriaOutputFieldKey.CREATED_ON.value,
            CriteriaOutputFieldKey.UPDATED_ON.value,
        ]
