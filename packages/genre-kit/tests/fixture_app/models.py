from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower
from the_music_tree_api_kit.commons_image.CommonsImage import commons_image_complete_constraint
from the_music_tree_api_kit.field.foreign_key.PrivateForeignKey import PrivateForeignKey
from the_music_tree_api_kit.field.foreign_key.PrivateManyToManyField import PrivateManyToManyField
from the_music_tree_api_kit.field.foreign_key.PrivateOneToOneField import PrivateOneToOneField
from the_music_tree_api_kit.private_unique_resource.PrivateUniqueResource import PrivateUniqueResource

from tests.fixture_app.manager import (
    AlbumManager,
    ArtistManager,
    CriteriaManager,
    CriteriaPlaylistManager,
    GenreManager,
    TrackManager,
)
from the_music_tree_genre_kit.criteria.AbstractCriteria import AbstractCriteria
from the_music_tree_genre_kit.criteria.children.genre.AbstractGenreCriteria import AbstractGenreCriteria
from the_music_tree_genre_kit.criteria.Fields import Fields as CriteriaFields
from the_music_tree_genre_kit.criteria.playlist.AbstractCriteriaPlaylist import AbstractCriteriaPlaylist
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel
from the_music_tree_genre_kit.manual_playlist.AbstractManualPlaylist import AbstractManualPlaylist
from the_music_tree_genre_kit.playlist.Fields import Fields as PlaylistFields
from the_music_tree_genre_kit.playlist.Playlist import Playlist as KitPlaylist
from the_music_tree_genre_kit.playlist.PlaylistManager import PlaylistManager as KitPlaylistManager
from the_music_tree_genre_kit.track.Track import Track as KitTrack
from the_music_tree_genre_kit.track.YoutubeUnplayableReason import YoutubeUnplayableReason


class Criteria(AbstractCriteria):
    objects: CriteriaManager = CriteriaManager()
    # Generated column, so bulk_create_mti is exercised against a model that has one.
    folded_name = models.GeneratedField(
        expression=Lower(CriteriaFields.NAME_INTERNAL), output_field=models.TextField(), db_persist=True
    )

    class Meta:
        app_label = "fixture_app"
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(**{f"{CriteriaFields.NAME_INTERNAL}": ""}), name="non_empty_name"
            ),
            models.UniqueConstraint(Lower(CriteriaFields.NAME_INTERNAL), "user", name="unique_name_per_user"),
        ]


class Genre(AbstractGenreCriteria, Criteria):  # type: ignore[django-manager-missing]
    criteria_ptr = PrivateOneToOneField(Criteria, on_delete=models.CASCADE, parent_link=True, related_name="genre")

    objects: GenreManager = GenreManager()

    class Meta:
        app_label = "fixture_app"
        constraints = [commons_image_complete_constraint("fixture_app_genre_image_complete")]


class Artist(PrivateUniqueResource):
    name = models.CharField(max_length=255, blank=True, default="")

    objects: ArtistManager = ArtistManager()

    if TYPE_CHECKING:
        albums: models.QuerySet[Album]
        tracks_of_artist: models.QuerySet[Track]

    class Meta:
        app_label = "fixture_app"


class Album(PrivateUniqueResource):
    name = models.CharField(max_length=255, blank=True, default="")
    album_artists = PrivateManyToManyField(Artist, blank=True, related_name="albums")

    objects: AlbumManager = AlbumManager()

    if TYPE_CHECKING:
        tracks_of_album: models.QuerySet[Track]

    class Meta:
        app_label = "fixture_app"


class Track(KitTrack):
    track = PrivateOneToOneField(KitTrack, on_delete=models.CASCADE, parent_link=True, related_name="fixture_track")
    genre = PrivateForeignKey(
        settings.CRITERIA_MODEL,
        on_delete=models.DO_NOTHING,
        null=True,
        blank=True,
        related_name="fixture_tracks_of_genre",
    )
    youtube_video_id = models.CharField(max_length=32, blank=True, default="")
    musicbrainz_recording_id = models.UUIDField(null=True, unique=True)
    is_manually_edited = models.BooleanField(default=False)
    youtube_unplayable_reason = models.CharField(
        max_length=32, choices=YoutubeUnplayableReason.choices, null=True, blank=True, default=None
    )

    objects: TrackManager = TrackManager()

    class Meta:
        app_label = "fixture_app"


class CriteriaPlaylist(AbstractCriteriaPlaylist, KitPlaylist):  # type: ignore[django-manager-missing]
    playlist = PrivateOneToOneField(
        KitPlaylist, on_delete=models.CASCADE, parent_link=True, related_name=PlaylistFields.CRITERIA_PLAYLIST
    )

    objects: CriteriaPlaylistManager = CriteriaPlaylistManager()

    class Meta:
        app_label = "fixture_app"


class ManualPlaylist(AbstractManualPlaylist, KitPlaylist):  # type: ignore[django-manager-missing]
    playlist = PrivateOneToOneField(
        KitPlaylist, on_delete=models.CASCADE, parent_link=True, related_name=PlaylistFields.MANUAL_PLAYLIST
    )

    objects: KitPlaylistManager = KitPlaylistManager()

    class Meta:
        app_label = "fixture_app"


CriteriaPlaylistManager.track_playlist_rel_model = TrackPlaylistRel
CriteriaPlaylistManager.track_model = Track
TrackManager.criteria_playlist_model = CriteriaPlaylist
