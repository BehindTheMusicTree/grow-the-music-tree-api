from io import StringIO
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status

from grow.artist_song.rebuild import rebuild_artist_song
from grow.model.album.Album import Album
from grow.model.artist.Artist import Artist
from grow.model.artist_song.ArtistSong import ArtistSong
from grow.model.artist_song.ArtistSongState import ArtistSongState
from grow.model.song.Song import Song
from tests.utils.AppTestCase import AppTestCase

NO_DRIFT = {"missing": 0, "orphaned": 0, "stale": 0}


class TestArtistSongProjection(AppTestCase):
    def setUp(self):
        super().setUp()
        self.factory = self.model_fixture_factory
        self.genre = self.factory.create_genre("Rock")

    def song(self, title: str, *artists: Artist, **kwargs) -> Song:
        song = self.factory.create_song(title, self.genre, **kwargs)
        for artist in artists:
            song.artists.add(artist)
        return song

    def rows(self):
        return set(ArtistSong.objects.values_list("artist_id", "song_id", "title", "album_year"))

    def test_rebuild_fills_swaps_and_marks_ready(self):
        handel = self.factory.create_artist("Handel")
        song = self.song("Messiah", handel)
        assert not ArtistSongState.load().ready

        assert rebuild_artist_song() == 1
        assert rebuild_artist_song() == 1

        state = ArtistSongState.load()
        assert state.ready and state.rebuilt_on is not None
        assert self.rows() == {(handel.pk, song.pk, "Messiah", None)}
        assert ArtistSong.objects.drift() == NO_DRIFT

    def test_rebuild_only_if_not_ready_is_a_noop_once_built(self):
        assert rebuild_artist_song(only_if_not_ready=True) == 0
        assert rebuild_artist_song(only_if_not_ready=True) is None

    def test_orm_writes_keep_projection_in_sync(self):
        handel = self.factory.create_artist("Handel")
        bach = self.factory.create_artist("Bach")
        song = self.song("Messiah", handel)
        rebuild_artist_song()
        created = self.song("Fugue", bach)

        Song.objects.update_instance(song, title="Messiah II")

        assert ArtistSong.objects.filter(song_id=created.pk, artist_id=bach.pk).exists()
        assert ArtistSong.objects.get(song_id=song.pk, artist_id=handel.pk).title == "Messiah II"
        assert ArtistSong.objects.drift() == NO_DRIFT

    def test_playback_policy_classifies_and_follows_youtube_writes(self):
        handel = self.factory.create_artist("Handel")
        restriction = {"mode": "allowed", "countries": ["FR"]}
        cases = {
            "open": ({"musicbrainz_recording_id": uuid4()}, {}),
            "no video": ({"youtube_video_id": None}, None),
            "unplayable": ({"youtube_unplayable_reason": "private"}, None),
            "nowhere": ({"youtube_region_restriction": {"mode": "allowed", "countries": []}}, None),
            "unrestricted": ({"youtube_region_restriction": {"mode": "unrestricted", "countries": []}}, {}),
            "blocked nowhere": ({"youtube_region_restriction": {"mode": "blocked", "countries": []}}, {}),
            "restricted": ({"youtube_region_restriction": restriction}, restriction),
        }
        songs = {title: self.song(title, handel, **fields) for title, (fields, _) in cases.items()}
        rebuild_artist_song()

        def policy(title):
            return ArtistSong.objects.get(song_id=songs[title].pk).playback_policy

        for title, (_, expected) in cases.items():
            assert policy(title) == expected, title

        with patch("grow.model.song.SongCurationManager.fetch_video_metadata", return_value=(None, restriction)):
            url = reverse("song-detail", kwargs={"pk": songs["open"].pk})
            response = self.api_client.patch(url, {"youtubeVideoId": "abc123defgh"}, format="json")

        assert response.status_code == status.HTTP_200_OK, response.content
        assert policy("open") == restriction
        assert ArtistSong.objects.drift() == NO_DRIFT

    def test_song_and_artist_deletion_cascade(self):
        handel = self.factory.create_artist("Handel")
        gone = self.song("Gone", handel)
        kept = self.song("Kept", handel)
        rebuild_artist_song()

        with CaptureQueriesContext(connection) as queries:
            gone.delete()
        assert not any('"grow_song_order"' in query["sql"] for query in queries)
        assert set(ArtistSong.objects.values_list("song_id", flat=True)) == {kept.pk}
        handel.delete()
        assert not ArtistSong.objects.exists()
        assert ArtistSong.objects.drift() == NO_DRIFT

    def test_album_year_change_follows_the_album(self):
        handel = self.factory.create_artist("Handel")
        album = self.factory.create_album("Water Music", year="1717")
        song = self.song("Alla Hornpipe", handel, album=album)
        rebuild_artist_song()
        assert ArtistSong.objects.get(song_id=song.pk).album_year == 1717

        Album.objects.update_instance(album, year="1720")

        assert ArtistSong.objects.get(song_id=song.pk).album_year == 1720
        assert ArtistSong.objects.drift() == NO_DRIFT

    def test_check_command_reports_drift(self):
        handel = self.factory.create_artist("Handel")
        song = self.song("Messiah", handel)
        call_command("rebuild_artist_song")
        call_command("rebuild_artist_song", "--check")

        with connection.cursor() as cursor:
            cursor.execute("UPDATE grow_artist_song SET title = 'x' WHERE song_id = %s", [song.pk])
        with pytest.raises(CommandError):
            call_command("rebuild_artist_song", "--check")

    def test_fingerprint_is_stamped_by_rebuild_and_clean_check_only(self):
        handel = self.factory.create_artist("Handel")
        self.song("Messiah", handel)
        assert ArtistSongState.load().fingerprint is None

        rebuild_artist_song()
        stamped = ArtistSongState.load().fingerprint
        assert stamped and len(stamped) == 64

        ArtistSongState.objects.update(fingerprint=None)
        call_command("rebuild_artist_song", "--check")
        assert ArtistSongState.load().fingerprint == stamped

        ArtistSongState.objects.update(fingerprint=None)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE grow_artist_song SET title = 'x'")
        with pytest.raises(CommandError):
            call_command("rebuild_artist_song", "--check")
        assert ArtistSongState.load().fingerprint is None

    def test_if_stale_skips_a_current_projection_and_rebuilds_a_stale_one(self):
        handel = self.factory.create_artist("Handel")
        self.song("Messiah", handel)
        out = StringIO()
        call_command("rebuild_artist_song", "--if-stale", stdout=out)
        assert "rebuilt" in out.getvalue()

        out = StringIO()
        call_command("rebuild_artist_song", "--if-stale", stdout=out)
        assert "current" in out.getvalue()

        ArtistSongState.objects.update(fingerprint="0" * 64)
        out = StringIO()
        call_command("rebuild_artist_song", "--if-stale", stdout=out)
        assert "rebuilt" in out.getvalue()
        assert ArtistSongState.load().fingerprint != "0" * 64

    def test_check_and_if_stale_are_mutually_exclusive(self):
        with pytest.raises(CommandError):
            call_command("rebuild_artist_song", "--check", "--if-stale")
