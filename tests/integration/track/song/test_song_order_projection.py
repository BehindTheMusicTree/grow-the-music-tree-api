import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from grow.model.album.Album import Album
from grow.model.song.Song import Song
from grow.model.song_order.SongOrder import SongOrder
from grow.model.song_order.SongOrderState import SongOrderState
from tests.utils.AppTestCase import AppTestCase


class TestSongOrderProjection(AppTestCase):
    def test_build_and_maintain_sort_keys_without_requiring_artist_credits(self):
        factory = self.model_fixture_factory
        genre = factory.create_genre("Rock")
        album = factory.create_album("Album", year="2002")
        uncredited = factory.create_song("Uncredited", genre, album=album)
        credited = factory.create_song("Credited", genre, album=album, first_release_year=1998)
        credited.artists.add(factory.create_artist("First"), factory.create_artist("Second"))
        assert not SongOrder.objects.exists()
        assert not SongOrderState.objects.filter(pk=1, ready=True).exists()

        call_command("rebuild_song_order")
        assert set(SongOrder.objects.values_list("song_id", "title", "album_year")) == {
            (uncredited.pk, "Uncredited", 2002),
            (credited.pk, "Credited", 1998),
        }
        assert SongOrderState.objects.get(pk=1).ready

        Album.objects.update_instance(album, year="n/a")
        Song.objects.update_instance(credited, title="Updated", first_release_year=None)
        uncredited.title = "Renamed directly"
        uncredited.save(update_fields=["title"])
        assert SongOrder.objects.get(song_id=uncredited.pk).title == "Renamed directly"
        long_title = "界" * 1024
        long_song = factory.create_song(long_title, genre)
        assert SongOrder.objects.get(song_id=long_song.pk).title == long_title
        assert SongOrder.objects.get(song_id=uncredited.pk).album_year is None
        assert SongOrder.objects.get(song_id=credited.pk).title == "Updated"
        assert SongOrder.objects.get(song_id=credited.pk).album_year is None
        album.delete()
        assert list(SongOrder.objects.values_list("song_id", flat=True)) == [long_song.pk]
        call_command("rebuild_song_order", "--check")

    def test_check_refuses_unbuilt_and_reports_drift_until_rebuilt(self):
        factory = self.model_fixture_factory
        song = factory.create_song("Song", factory.create_genre("Rock"))
        with pytest.raises(CommandError, match="not ready"):
            call_command("rebuild_song_order", "--check")
        call_command("rebuild_song_order")
        SongOrder.objects.filter(song_id=song.pk).update(title="Stale")
        with pytest.raises(CommandError, match="stale=1"):
            call_command("rebuild_song_order", "--check")
        call_command("rebuild_song_order")
        call_command("rebuild_song_order", "--check")
        assert SongOrder.objects.get(song_id=song.pk).title == "Song"

    def test_rebuild_refuses_to_change_table_grants(self):
        call_command("rebuild_song_order")
        with connection.cursor() as cursor:
            cursor.execute("GRANT SELECT ON grow_song_order TO PUBLIC")
        with pytest.raises(CommandError, match="change table ownership or grants"):
            call_command("rebuild_song_order")
        with connection.cursor() as cursor:
            cursor.execute("REVOKE SELECT ON grow_song_order FROM PUBLIC")
        call_command("rebuild_song_order", "--check")
