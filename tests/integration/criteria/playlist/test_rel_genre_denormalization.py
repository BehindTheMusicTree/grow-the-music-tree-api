from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.db import connection
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel
from the_music_tree_genre_kit.track.Track import Track

from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from grow.model.song.Song import Song
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents, move_song_genre


class TestRelGenreDenormalization(AppTestCase):
    def assert_in_sync(self):
        effective = dict(Song.objects.values_list("pk", "membership_genre_id"))
        stale = [rel.pk for rel in TrackPlaylistRel.objects.all() if rel.genre_id != effective.get(rel.track_id)]
        assert stale == []

    def test_membership_insert_copies_track_genre(self):
        genre = self.model_fixture_factory.create_genre("Genre")
        song = self.model_fixture_factory.create_song("Song", genre=genre)
        install_graph_from_parents()
        playlist = GenrePlaylist.objects.get(criteria=genre)
        assert TrackPlaylistRel.objects.get(playlist=playlist, track=song).genre_id == genre.pk
        TrackPlaylistRel.objects.filter(playlist=playlist, track=song).delete()
        TrackPlaylistRel.objects.bulk_create([TrackPlaylistRel(playlist=playlist, track=song, user=None)])
        self.assert_in_sync()
        assert TrackPlaylistRel.objects.get(playlist=playlist, track=song).genre_id == genre.pk

    def test_track_genre_change_updates_memberships(self):
        factory = self.model_fixture_factory
        parent = factory.create_genre("Parent")
        child = factory.create_genre("Child", parent=parent)
        song = factory.create_song("Song", genre=child)
        install_graph_from_parents()
        for genre in (parent, None, child):
            move_song_genre(song, genre)
            self.assert_in_sync()
        assert TrackPlaylistRel.objects.filter(track=song).exclude(genre_id=child.pk).count() == 0

    def test_backfill_fills_null_genres(self):
        genre = self.model_fixture_factory.create_genre("Genre")
        song = self.model_fixture_factory.create_song("Song", genre=genre)
        install_graph_from_parents()
        rel = TrackPlaylistRel.objects.get(track=song, playlist=GenrePlaylist.objects.get(criteria=genre))
        TrackPlaylistRel.objects.filter(pk=rel.pk).update(genre=None)
        assert TrackPlaylistRel.objects.get(pk=rel.pk).genre_id is None
        # Migration history: 0118's backfill copies the legacy column, so it must hold the song's genre here.
        Track.objects.filter(pk=song.pk).update(genre=genre)
        migration = import_module("grow.migrations.0118_maintain_track_playlist_rel_genre")
        # The migration only needs these two members of the schema editor.
        editor = SimpleNamespace(connection=connection, execute=lambda sql: connection.cursor().execute(sql))
        migration.forwards(None, editor)
        self.assert_in_sync()

    def test_backfill_repairs_a_stale_genre(self):
        factory = self.model_fixture_factory
        genre = factory.create_genre("Genre")
        other = factory.create_genre("Other")
        song = factory.create_song("Song", genre=genre)
        migration = import_module("grow.migrations.0118_maintain_track_playlist_rel_genre")
        editor = SimpleNamespace(connection=connection, execute=lambda sql: connection.cursor().execute(sql))
        # The semantic projection owns `genre_id` now; step back to the legacy triggers this migration installs.
        import_module("grow.migrations.0142_semantic_playlist_projection").backwards(apps, editor)
        migration.backwards(None, editor)
        Track.objects.filter(pk=song.pk).update(genre=other)
        assert TrackPlaylistRel.objects.filter(track=song).exclude(genre_id=other.pk).exists()
        migration.forwards(None, editor)
        # 0118's backfill copies the legacy column, the only genre it knows.
        assert TrackPlaylistRel.objects.filter(track=song).exclude(genre_id=other.pk).count() == 0
