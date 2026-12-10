from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel

from grow.genre_graph.service import set_song_genre, song_genre
from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from grow.model.song.Song import Song
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents

PROVENANCE = {"decisionId": "test-song-genre", "source": "test", "rationale": "Synthetic test decision."}


class TestCase(AppTestCase):
    def test_genre_removed_then_removed_from_genre_playlists_and_added_to_genreless_playlist(self):
        rock_criteria = self.model_fixture_factory.create_genre(name="Rock")
        punk_criteria = self.model_fixture_factory.create_genre(name="Punk", parent=rock_criteria)
        track = self.model_fixture_factory.create_song(title="wech", genre=punk_criteria)
        install_graph_from_parents()

        set_song_genre(track, None, provenance=PROVENANCE)
        Song.objects.record_semantic_genre_change(track, old_genre=punk_criteria, actor=None)

        assert song_genre(track) is None

        assert not TrackPlaylistRel.objects.filter(playlist=rock_criteria.criteria_playlist, track=track).exists()
        assert not TrackPlaylistRel.objects.filter(playlist=punk_criteria.criteria_playlist, track=track).exists()

        genreless_playlist = GenrePlaylist.objects.get(user=None, criteria=None)
        tracks_dict_by_position = genreless_playlist.tracks_dict_by_position
        assert len(tracks_dict_by_position) == 1
        assert tracks_dict_by_position[1].uuid == track.uuid
