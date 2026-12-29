from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models, router, transaction
from django.db.models import Q
from django.db.models.query import QuerySet
from the_music_tree_api_kit.field.AppCharField import AppCharField
from the_music_tree_api_kit.field.foreign_key.PrivateManyToManyField import PrivateManyToManyField
from the_music_tree_genre_kit.track_mixin.TrackMixin import TrackMixin

from grow.genre_music.source_gate import lock_catalogue_sources
from grow.model.artist.Artist import Artist
from grow.model.artist.Fields import Fields as ArtistFields
from grow.song_order.maintenance import refresh_album

from .AlbumManager import AlbumManager
from .Fields import Fields

if TYPE_CHECKING:
    from the_music_tree_genre_kit.track.Track import Track

    from grow.model.track.Fields import Fields as TrackFields


class Album(TrackMixin):
    _name = AppCharField(max_length=settings.ALBUM_NAME_LEN_MAX, default=None, db_column=Fields.NAME_PUBLIC)
    year = AppCharField(max_length=4, default=None, null=True)
    musicbrainz_release_group_id = models.UUIDField(null=True, blank=True, unique=True)
    primary_type = models.TextField(null=True, blank=True)
    secondary_types = models.JSONField(default=list, blank=True)
    album_artists: QuerySet[Artist] = PrivateManyToManyField(Artist, related_name=ArtistFields.ALBUMS)  # type: ignore

    objects: AlbumManager = AlbumManager()

    def save(self, *args, **kwargs) -> None:
        fields = kwargs.get("update_fields")
        if self._state.adding or (fields is not None and "year" not in fields):
            super().save(*args, **kwargs)
            return
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            lock_catalogue_sources(using=using)
            super().save(*args, **kwargs)
            refresh_album(self.pk, using=using)

    @property
    def name(self) -> str:
        return self._name

    @property
    def tracks(self) -> models.QuerySet[Track]:
        return getattr(self, Fields.TRACKS_RELATED_NAME)

    @property
    def tracks_sorted(self) -> models.QuerySet[Track]:
        from grow.model.track.Fields import Fields as TrackFields

        return self.tracks.annotate(null_position=Q(track_number__isnull=True)).order_by(
            "null_position", TrackFields.TRACK_NUMBER, TrackFields.TITLE
        )

    user = None  # ownerless catalogue row, field inherited from PrivateModel (#898)

    class Meta:
        db_table = "grow_album"
        constraints = [models.CheckConstraint(condition=~models.Q(_name=""), name="album_non_empty_name")]

    def __str__(self) -> str:
        string = f"{self.uuid} | {self._name}"

        # Get artist names directly from the database to avoid recursion
        artist_names = self.album_artists.values_list("_name", flat=True)
        if artist_names:
            string += f" by {', '.join(artist_names)}"
        else:
            string += " [No Artist]"

        tracks: list[Track] = list(self.tracks.all())
        if tracks:
            track_details = []
            for track in tracks:
                track_position = f"{track.track_number}." if track.track_number else "--."
                track_artists = ", ".join(str(artist) for artist in track.artists.all())
                track_artists = f"{track_artists} | " if track_artists else "[No Artist] | "
                track_details.append(f"{track_position}{track_artists}{track.title}")
            track_details_str = "; ".join(track_details)
            string += f" | Tracks: {track_details_str}"

        return string
