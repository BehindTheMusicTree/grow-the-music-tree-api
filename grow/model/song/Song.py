from django.conf import settings
from django.db import models, router, transaction
from django.db.models import QuerySet
from the_music_tree_api_kit.field.AppCharField import AppCharField
from the_music_tree_api_kit.field.foreign_key.PrivateOneToOneField import PrivateOneToOneField
from the_music_tree_genre_kit.track.Fields import Fields as TrackFields
from the_music_tree_genre_kit.track.Track import Track as KitTrack
from the_music_tree_genre_kit.track.YoutubeUnplayableReason import YoutubeUnplayableReason

from grow.genre_music.source_gate import lock_catalogue_sources
from grow.model.artist.Artist import Artist
from grow.model.song.playable import PLAYABLE, RESTRICTED_POLICY
from grow.model.track.Fields import Fields
from grow.model.track.TrackManager import TrackManager
from grow.song_order.maintenance import refresh


class Song(KitTrack):
    track = PrivateOneToOneField(
        KitTrack, on_delete=models.CASCADE, parent_link=True, related_name=Fields.SONG_RELATED_NAME
    )
    youtube_video_id = AppCharField(max_length=settings.SONG_YOUTUBE_VIDEO_ID_LEN_MAX, null=True, blank=True)
    musicbrainz_recording_id = models.UUIDField(null=True, blank=True, unique=True)
    youtube_unplayable_reason = models.CharField(
        max_length=32, choices=YoutubeUnplayableReason.choices, null=True, blank=True
    )
    youtube_region_restriction = models.JSONField(null=True, blank=True)
    youtube_view_count = models.PositiveBigIntegerField(null=True, blank=True)
    is_manually_edited = models.BooleanField(default=False)
    first_release_year = models.PositiveSmallIntegerField(null=True, blank=True)
    # MusicBrainz recordings grouped into this song (live versions, remasters, compilations): a popularity signal.
    recording_count = models.PositiveIntegerField(null=True, blank=True)
    # The song's effective genre, derived and maintained by database triggers from the `grow` dataset's assignment.
    # Never written directly. Named apart from the inherited `genre`.
    membership_genre = models.ForeignKey(
        "grow.Genre", db_column="genre_id", null=True, on_delete=models.SET_NULL, related_name="+"
    )

    objects: TrackManager[Song] = TrackManager()

    class Meta:
        db_table = "grow_song"
        indexes = [
            models.Index(
                fields=["track"],
                include=["youtube_region_restriction"],
                name="grow_song_restricted_idx",
                condition=RESTRICTED_POLICY,
            ),
            # Counts a genre selection's playable songs without reading the song table (#956).
            models.Index(
                fields=["membership_genre", "track"],
                include=["youtube_region_restriction"],
                name="grow_song_playable_genre_idx",
                condition=PLAYABLE,
            ),
        ]
        verbose_name = "Song"
        verbose_name_plural = "Songs"

    def save(self, *args, **kwargs) -> None:
        fields = kwargs.get("update_fields")
        if fields is not None and not {"title", "album", "album_id", "first_release_year"}.intersection(fields):
            super().save(*args, **kwargs)
            return
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            lock_catalogue_sources(using=using)
            super().save(*args, **kwargs)
            refresh([self.pk], using=using)

    @property
    def relative_url(self) -> str:
        return f"library/songs/{self.uuid}/"

    def __str__(self):
        position_str = f"#{self.track_number}" if self.track_number else "#--"

        artists: QuerySet[Artist] = self.artists.all()
        artists_str = (
            ", ".join(artist.name for artist in artists) if self.artists.exists() else f"[no {TrackFields.ARTISTS}]"
        )
        album_str = str(self.album) if self.album else f"[no {TrackFields.ALBUM}]"

        from grow.genre_graph.service import song_genre

        genre = song_genre(self)
        genre_str = f"{Fields.GENRE}: {genre}" if genre else f"{Fields.GENRE}: --"
        rating_str = f"{TrackFields.RATING}: {self.rating}" if self.rating else f"{TrackFields.RATING}: --"
        language_str = f"{TrackFields.LANGUAGE}: {self.language}" if self.language else f"{TrackFields.LANGUAGE}: --"

        return (
            f"{self.uuid} | {position_str} | '{self.title}' by {artists_str} | {album_str} | "
            f"{genre_str} | {rating_str} | {language_str} | " + f"{TrackFields.CREATED_ON}: {self.created_on}"
        )

    def simple_str(self) -> str:
        artists: QuerySet[Artist] = self.artists.all()
        artists_str = (
            ", ".join(artist.name for artist in artists) if self.artists.exists() else f"no {TrackFields.ARTISTS}"
        )
        return f"{self.uuid} | '{self.title}' by {artists_str}"
