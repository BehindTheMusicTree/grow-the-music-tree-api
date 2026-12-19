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
