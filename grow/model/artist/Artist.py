import uuid
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models
from django.db.models import F, Func
from the_music_tree_api_kit.commons_image.CommonsImage import CommonsImage, commons_image_complete_constraint
from the_music_tree_api_kit.field.AppCharField import AppCharField
from the_music_tree_genre_kit.track_mixin.TrackMixin import TrackMixin

from .ArtistManager import ArtistManager
from .Fields import Fields

if TYPE_CHECKING:
    from the_music_tree_genre_kit.track.Track import Track

    from grow.model.album.Album import Album
    from grow.model.artist_alias.ArtistAlias import ArtistAlias
    from grow.model.artist_link.ArtistLink import ArtistLink
    from grow.model.artist_membership.ArtistMembership import ArtistMembership
    from grow.model.artist_place.ArtistPlace import ArtistPlace

# MusicBrainz's special-purpose artists (https://musicbrainz.org/doc/Style/Unknown_and_untitled/Special_purpose_artist),
# placeholders without a page of their own. Mirrors SPECIAL_PURPOSE_ARTIST_IDS in the-music-tree-pipelines'
# gold/src/gold/artist_export.py: keep the two in sync.
SPECIAL_PURPOSE_ARTIST_MBIDS = frozenset(
    uuid.UUID(mbid)
    for mbid in (
        "89ad4ac3-39f7-470e-963a-56509c546377",  # Various Artists
        "125ec42a-7229-4250-afc5-e057484327fe",  # [unknown]
        "f731ccc4-e22a-43af-a747-64213329e088",  # [anonymous]
        "9be7f096-97ec-4615-8957-8d40b5dcbc41",  # [traditional]
        "eec63d3c-3b81-4ad4-b1e4-7c147d4d2b61",  # [no artist]
        "33cf029c-63b0-41a0-9855-be2a3665fb3b",  # [data]
        "314e1c25-dde7-4e4d-b2f4-0a7b9f7c56dc",  # [dialogue]
        "66ea0139-149f-4a0c-8fbf-5ea9ec4a6e49",  # [Disney]
        "c06aa285-520e-40c0-b776-83d2c9e8a6d1",  # Deleted Artist
    )
)


class Artist(TrackMixin, CommonsImage):
    class OriginSource(models.TextChoices):
        BEGIN_AREA = "begin_area"
        AREA = "area"

    class Type(models.TextChoices):
        PERSON = "person"
        GROUP = "group"
        ORCHESTRA = "orchestra"
        CHOIR = "choir"
        CHARACTER = "character"
        OTHER = "other"

    _name = AppCharField(max_length=settings.ARTIST_NAME_LEN_MAX, default=None, db_column=Fields.NAME_PUBLIC)

    # Folded name stored so the trigram index and search scoring don't recompute unaccent per row.
    folded_name = models.GeneratedField(
        expression=Func(F("_name"), function="grow_search_norm"),
        output_field=models.TextField(),
        db_persist=True,
    )

    musicbrainz_artist_id = models.UUIDField(null=True, blank=True, unique=True)
    type = models.TextField(choices=Type.choices, null=True, blank=True)
    country = models.CharField(max_length=2, null=True, blank=True)
    begin_year = models.SmallIntegerField(null=True, blank=True)
    end_year = models.SmallIntegerField(null=True, blank=True)
    ended = models.BooleanField(default=False)
    disambiguation = models.TextField(null=True, blank=True)
    # Songs crediting the artist, playable or not, kept by the songs import merge to rank search results. Search reads
    # name starts by popularity through `grow_artist_search_name_idx` (migration 0250, raw SQL).
    recording_count = models.PositiveIntegerField(db_default=0)
    # Place of origin: MusicBrainz begin_area, else area (`origin_source`). Wikidata id, point and map region are
    # best-effort enrichments, null when Wikidata or the region map doesn't know the place.
    origin_name = models.TextField(null=True, blank=True)
    origin_kind = models.TextField(null=True, blank=True)
    origin_source = models.TextField(choices=OriginSource.choices, null=True, blank=True)
    origin_wikidata_id = models.CharField(max_length=32, null=True, blank=True)
    origin_longitude = models.FloatField(null=True, blank=True)
    origin_latitude = models.FloatField(null=True, blank=True)
    origin_region_id = models.CharField(max_length=64, null=True, blank=True)

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_special_purpose(self) -> bool:
        return self.musicbrainz_artist_id in SPECIAL_PURPOSE_ARTIST_MBIDS

    if TYPE_CHECKING:
        albums: models.QuerySet[Album]
        members: models.QuerySet[ArtistMembership]
        member_of: models.QuerySet[ArtistMembership]
        links: models.QuerySet[ArtistLink]
        aliases: models.QuerySet[ArtistAlias]
        places: models.QuerySet[ArtistPlace]

    objects: ArtistManager = ArtistManager()

    @property
    def tracks(self) -> models.QuerySet[Track]:
        return getattr(self, Fields.TRACKS_RELATED_NAME)

    user = None  # ownerless catalogue row, field inherited from PrivateModel (#898)

    class Meta:
        db_table = "grow_artist"
        constraints = [
            models.CheckConstraint(condition=~models.Q(_name=""), name="artist_non_empty_name"),
            commons_image_complete_constraint("artist_image_complete"),
            models.CheckConstraint(
                condition=models.Q(origin_name__isnull=False, origin_source__isnull=False)
                | models.Q(
                    origin_name__isnull=True,
                    origin_kind__isnull=True,
                    origin_source__isnull=True,
                    origin_wikidata_id__isnull=True,
                    origin_longitude__isnull=True,
                    origin_latitude__isnull=True,
                    origin_region_id__isnull=True,
                ),
                name="artist_origin_complete",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.uuid} | {self._name}"
