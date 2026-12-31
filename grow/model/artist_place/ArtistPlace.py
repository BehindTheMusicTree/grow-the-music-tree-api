from django.db import models

from grow.model.artist.Artist import Artist
from grow.model.artist.Fields import Fields as ArtistFields

from .Relationship import RELATIONSHIPS_BY_SOURCE, Relationship
from .Source import Source


class ArtistPlace(models.Model):
    """
    A place of an artist as one source states it. Sources that disagree are both kept: MusicBrainz areas (identified by
    their area id) and Wikidata claims (identified by their item id).
    """

    artist = models.ForeignKey(Artist, on_delete=models.CASCADE, related_name=ArtistFields.PLACES)
    source = models.TextField(choices=Source.choices)
    relationship = models.TextField(choices=Relationship.choices)
    name = models.TextField(null=True, blank=True)
    kind = models.TextField(null=True, blank=True)
    musicbrainz_area_id = models.UUIDField(null=True, blank=True)
    wikidata_id = models.TextField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    latitude = models.FloatField(null=True, blank=True)
    region_id = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        db_table = "grow_artist_place"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    source=Source.MUSICBRAINZ,
                    relationship__in=sorted(RELATIONSHIPS_BY_SOURCE[Source.MUSICBRAINZ]),
                    name__isnull=False,
                    musicbrainz_area_id__isnull=False,
                )
                | models.Q(
                    source=Source.WIKIDATA,
                    relationship__in=sorted(RELATIONSHIPS_BY_SOURCE[Source.WIKIDATA]),
                    musicbrainz_area_id__isnull=True,
                    wikidata_id__isnull=False,
                ),
                name="artist_place_source_shape",
            ),
            models.CheckConstraint(
                condition=models.Q(longitude__isnull=True, latitude__isnull=True)
                | models.Q(longitude__isnull=False, latitude__isnull=False),
                name="artist_place_point_complete",
            ),
            models.UniqueConstraint(
                fields=["artist", "relationship", "musicbrainz_area_id"],
                condition=models.Q(source=Source.MUSICBRAINZ),
                name="artist_place_musicbrainz_unique",
            ),
            models.UniqueConstraint(
                fields=["artist", "relationship", "wikidata_id"],
                condition=models.Q(source=Source.WIKIDATA),
                name="artist_place_wikidata_unique",
            ),
        ]
