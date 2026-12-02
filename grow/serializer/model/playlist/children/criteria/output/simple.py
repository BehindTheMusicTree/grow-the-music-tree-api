from django.core.exceptions import ImproperlyConfigured
from rest_framework import serializers
from the_music_tree_api_kit.serializer.EagerLoadingMixin import EagerLoadingMixin
from the_music_tree_genre_kit.criteria.children.genre.CriteriaScene import CriteriaScene
from the_music_tree_genre_kit.criteria.track_playlist_rel.tracks_count_annotation import tracks_count_annotation

from grow.model.playlist.children.criteria.CriteriaPlaylist import CriteriaPlaylist
from grow.serializer.model.criteria.output.simple import CriteriaSimpleSerializer
from grow.serializer.model.playlist.base.output.Fields import Fields as PlaylistOutputFields
from grow.serializer.model.playlist.children.criteria.output.Fields import Fields as AvailableFields
from grow.serializer.model.playlist.children.criteria.output.minimum import CriteriaPlaylistMinimumSerializer


class Fields:
    UUID = AvailableFields.UUID
    NAME = AvailableFields.NAME
    TRACKS_COUNT_INTERNAL = AvailableFields.TRACKS_COUNT_INTERNAL
    TRACKS_COUNT_PUBLIC = AvailableFields.TRACKS_COUNT_PUBLIC
    CRITERIA = AvailableFields.CRITERIA
    PARENT = AvailableFields.PARENT
    ROOT = AvailableFields.ROOT
    CREATED_ON = AvailableFields.CREATED_ON
    UPDATED_ON = AvailableFields.UPDATED_ON
    IS_UNACCEPTED_ROOT = "is_unaccepted_root"
    IS_UMBRELLA = "is_umbrella"
    SCENE = "scene"
    VIEWS_COUNT = "views_count"


class CriteriaPlaylistSimpleSerializer(EagerLoadingMixin, serializers.ModelSerializer):
    criteria = CriteriaSimpleSerializer(allow_null=True)
    parent = CriteriaPlaylistMinimumSerializer(allow_null=True)
    root = CriteriaPlaylistMinimumSerializer()  # type: ignore
    tracks_count = serializers.IntegerField(source=PlaylistOutputFields.TRACKS_COUNT_ANNOTATED)
    name = serializers.CharField(read_only=True)  # the model property carries no type hint
    is_unaccepted_root = serializers.SerializerMethodField()
    is_umbrella = serializers.SerializerMethodField()
    scene = serializers.SerializerMethodField()
    views_count = serializers.IntegerField()

    @classmethod
    def setup_queryset(cls, queryset, prefix=""):
        queryset = CriteriaPlaylistMinimumSerializer.setup_queryset(queryset, prefix)
        queryset = CriteriaSimpleSerializer.setup_queryset(queryset, prefix=f"{prefix}{Fields.CRITERIA}__")
        for nested in (Fields.PARENT, Fields.ROOT):
            queryset = CriteriaPlaylistMinimumSerializer.setup_queryset(
                queryset, prefix=f"{prefix}{Fields.CRITERIA}__{nested}__criteria_playlist__"
            )
        return queryset.annotate(**{PlaylistOutputFields.TRACKS_COUNT_ANNOTATED: tracks_count_annotation()})

    def get_is_unaccepted_root(self, instance: CriteriaPlaylist) -> bool:
        # A plain BooleanField source would emit null, not its default, for non-genre criteria (DRF maps a missing
        # reverse one-to-one to None); getattr's default covers both that and the criteria-less Genreless row.
        genre = getattr(instance.criteria, "genre", None)
        return genre is not None and genre.is_unaccepted_root

    def get_is_umbrella(self, instance: CriteriaPlaylist) -> bool:
        genre = getattr(instance.criteria, "genre", None)
        return genre is not None and genre.is_umbrella

    def get_scene(self, instance: CriteriaPlaylist) -> CriteriaScene | None:
        genre = getattr(instance.criteria, "genre", None)
        return CriteriaScene(genre.scene) if genre is not None and genre.scene else None

    def to_representation(self, instance):
        if not isinstance(instance, CriteriaPlaylist):
            raise ImproperlyConfigured("Invalid instance type")
        return super().to_representation(instance)

    class Meta:
        model = CriteriaPlaylist
        fields = [
            Fields.UUID,
            Fields.NAME,
            Fields.CRITERIA,
            Fields.PARENT,
            Fields.ROOT,
            Fields.TRACKS_COUNT_PUBLIC,
            Fields.VIEWS_COUNT,
            Fields.IS_UNACCEPTED_ROOT,
            Fields.IS_UMBRELLA,
            Fields.SCENE,
            Fields.CREATED_ON,
            Fields.UPDATED_ON,
        ]
