from functools import cached_property

from django.db.models import Prefetch
from drf_spectacular.utils import extend_schema_field, extend_schema_serializer
from rest_framework import serializers
from the_music_tree_api_kit.commons_image.helpers import commons_image_representation
from the_music_tree_api_kit.serializer.EagerLoadingMixin import EagerLoadingMixin

from grow.model.album.Album import Album
from grow.model.album.Fields import Fields as AlbumFields
from grow.model.artist.Artist import Artist
from grow.model.artist_link.ArtistLink import ArtistLink
from grow.model.artist_link.Fields import Fields as LinkFields
from grow.model.artist_membership.ArtistMembership import ArtistMembership
from grow.model.artist_membership.Fields import Fields as MembershipFields
from grow.model.artist_place.ArtistPlace import ArtistPlace
from grow.model.artist_place.Fields import Fields as PlaceFields
from grow.model.artist_place.Relationship import Relationship
from grow.model.artist_place.Source import Source
from grow.region_map.drawn_regions import drawn_region_ids
from grow.serializer.model.artist.minimum import ArtistMinimumSerializer
from grow.serializer.model.artist.simple import playable_tracks_count, tracks_count
from grow.serializer.schema.common import CommonsImageRepresentationSerializer

from .Fields import Fields

ARTIST = "artist"


class ArtistOriginSerializer(serializers.Serializer):
    name = serializers.CharField()
    kind = serializers.CharField(allow_null=True)
    source = serializers.ChoiceField(choices=Artist.OriginSource.choices)
    wikidata_id = serializers.CharField(allow_null=True)
    longitude = serializers.FloatField(allow_null=True)
    latitude = serializers.FloatField(allow_null=True)
    region_id = serializers.CharField(allow_null=True)


class ArtistPlaceSerializer(serializers.Serializer):
    relationship = serializers.ChoiceField(choices=Relationship.choices)
    source = serializers.ChoiceField(choices=Source.choices)
    name = serializers.CharField(allow_null=True)
    kind = serializers.CharField(allow_null=True)
    wikidata_id = serializers.CharField(allow_null=True)
    longitude = serializers.FloatField(allow_null=True)
    latitude = serializers.FloatField(allow_null=True)
    region_id = serializers.CharField(allow_null=True)


class ArtistMembershipSerializer(serializers.ModelSerializer):
    """A membership seen from one side: `artist` is the other party (`member` or `group`)."""

    artist = ArtistMinimumSerializer(source=MembershipFields.MEMBER)  # rebound to `counterpart` in get_fields
    roles = serializers.ListField(child=serializers.CharField())

    def __init__(self, *args, counterpart: str, **kwargs):
        self._counterpart = counterpart
        super().__init__(*args, **kwargs)

    def get_fields(self):
        fields = super().get_fields()
        fields[ARTIST] = ArtistMinimumSerializer(source=self._counterpart)
        return fields

    class Meta:
        model = ArtistMembership
        fields = [
            ARTIST,
            MembershipFields.BEGIN_YEAR,
            MembershipFields.END_YEAR,
            MembershipFields.ENDED,
            MembershipFields.ROLES,
        ]


@extend_schema_serializer(component_name="ArtistLink")
class _LinkSerializer(serializers.ModelSerializer):
    class Meta:
        model = ArtistLink
        fields = [LinkFields.KIND, LinkFields.URL]


@extend_schema_serializer(component_name="ArtistAlbum")
class _AlbumSerializer(serializers.ModelSerializer):
    secondary_types = serializers.ListField(child=serializers.CharField())

    class Meta:
        model = Album
        fields = [
            AlbumFields.UUID,
            AlbumFields.NAME_PUBLIC,
            AlbumFields.YEAR,
            AlbumFields.PRIMARY_TYPE,
            AlbumFields.SECONDARY_TYPES,
        ]


@extend_schema_serializer(deprecate_fields=["origin"])
class ArtistDetailedSerializer(EagerLoadingMixin, serializers.ModelSerializer):
    links = _LinkSerializer(many=True)
    members = ArtistMembershipSerializer(many=True, counterpart=MembershipFields.MEMBER)
    member_of = ArtistMembershipSerializer(many=True, counterpart=MembershipFields.GROUP)
    albums = _AlbumSerializer(many=True)
    tracks_count = serializers.IntegerField(source=Fields.TRACKS_COUNT_ANNOTATED)
    playable_tracks_count = serializers.IntegerField()
    image = serializers.SerializerMethodField()
    origin = serializers.SerializerMethodField()
    places = serializers.SerializerMethodField()

    @cached_property
    def _drawn_region_ids(self) -> frozenset[str]:
        # One query per read: shared by the origin and every place.
        return drawn_region_ids()

    def _drawn_region(self, region_id: str | None) -> str | None:
        # Imported separately from the region map, so only a region the latest index draws resolves on /map.
        return region_id if region_id is not None and region_id in self._drawn_region_ids else None

    @extend_schema_field(CommonsImageRepresentationSerializer(allow_null=True))
    def get_image(self, artist: Artist) -> dict | None:
        return commons_image_representation(artist)

    @extend_schema_field(ArtistOriginSerializer(allow_null=True))
    def get_origin(self, artist: Artist) -> dict | None:
        if artist.origin_name is None:
            return None
        return {
            "name": artist.origin_name,
            "kind": artist.origin_kind,
            "source": artist.origin_source,
            "wikidata_id": artist.origin_wikidata_id,
            "longitude": artist.origin_longitude,
            "latitude": artist.origin_latitude,
            "region_id": self._drawn_region(artist.origin_region_id),
        }

    @extend_schema_field(ArtistPlaceSerializer(many=True))
    def get_places(self, artist: Artist) -> list[dict]:
        return [
            {
                "relationship": place.relationship,
                "source": place.source,
                "name": place.name,
                "kind": place.kind,
                "wikidata_id": place.wikidata_id,
                "longitude": place.longitude,
                "latitude": place.latitude,
                "region_id": self._drawn_region(place.region_id),
            }
            for place in artist.places.all()
        ]

    @classmethod
    def setup_queryset(cls, queryset, prefix=""):
        def ordered(model, *order_by):
            return model._default_manager.order_by(*order_by, "pk")

        return queryset.annotate(
            **{
                Fields.TRACKS_COUNT_ANNOTATED: tracks_count(prefix),
                Fields.PLAYABLE_TRACKS_COUNT: playable_tracks_count(prefix),
            }
        ).prefetch_related(
            Prefetch(f"{prefix}{Fields.LINKS}", ordered(ArtistLink, LinkFields.KIND, LinkFields.URL)),
            Prefetch(
                f"{prefix}{Fields.MEMBERS}",
                ordered(ArtistMembership, MembershipFields.BEGIN_YEAR).select_related(MembershipFields.MEMBER),
            ),
            Prefetch(
                f"{prefix}{Fields.MEMBER_OF}",
                ordered(ArtistMembership, MembershipFields.BEGIN_YEAR).select_related(MembershipFields.GROUP),
            ),
            Prefetch(f"{prefix}{Fields.ALBUMS}", ordered(Album, AlbumFields.YEAR, AlbumFields.NAME_INTERNAL)),
            Prefetch(
                f"{prefix}{Fields.PLACES}",
                ordered(
                    ArtistPlace,
                    PlaceFields.SOURCE,
                    PlaceFields.RELATIONSHIP,
                    PlaceFields.WIKIDATA_ID,
                    PlaceFields.MUSICBRAINZ_AREA_ID,
                ),
            ),
        )

    class Meta:
        model = Artist
        fields = [
            Fields.UUID,
            Fields.NAME_PUBLIC,
            Fields.MUSICBRAINZ_ARTIST_ID,
            Fields.TYPE,
            Fields.COUNTRY,
            Fields.BEGIN_YEAR,
            Fields.END_YEAR,
            Fields.ENDED,
            Fields.IMAGE,
            Fields.ORIGIN,
            Fields.PLACES,
            Fields.LINKS,
            Fields.MEMBERS,
            Fields.MEMBER_OF,
            Fields.ALBUMS,
            Fields.TRACKS_COUNT_PUBLIC,
            Fields.PLAYABLE_TRACKS_COUNT,
            Fields.CREATED_ON,
            Fields.UPDATED_ON,
        ]
