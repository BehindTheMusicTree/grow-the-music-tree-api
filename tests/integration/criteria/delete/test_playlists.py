from rest_framework import status
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel

from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from tests.integration.criteria.GenreTestCase import GenreTestCase
from tests.utils.song_graph import install_graph_from_parents


class TestCase(GenreTestCase):
    def test_delete_root_criteria_with_children_then_direct_tracks_in_criterialess_playlist_in_track_id_order(self):
        genreless_track_added_first = self.model_fixture_factory.create_song(title="genreless first", genre=None)
        genreless_track_added_second = self.model_fixture_factory.create_song(title="genreless second", genre=None)

        rock_criteria = self.model_fixture_factory.create_genre(name="rock")
        indie_criteria = self.model_fixture_factory.create_genre(name="indie", parent=rock_criteria)

        rock_track_added_third = self.model_fixture_factory.create_song(title="rock third", genre=rock_criteria)
        indie_track_added_fourth = self.model_fixture_factory.create_song(title="indie fourth", genre=indie_criteria)
        rock_track_added_fifth = self.model_fixture_factory.create_song(title="rock fifth", genre=rock_criteria)

        install_graph_from_parents()
        response = self._delete_genre(uuid=rock_criteria.uuid)

        assert response.status_code == status.HTTP_204_NO_CONTENT

        genreless_playlist = GenrePlaylist.objects.get(user=None, criteria=None)
        genreless_tracks = [
            genreless_track_added_first,
            genreless_track_added_second,
            rock_track_added_third,
            rock_track_added_fifth,
        ]
        assert list(
            TrackPlaylistRel.objects.filter(playlist=genreless_playlist)
            .order_by("track_id")
            .values_list("track_id", flat=True)
        ) == sorted(track.pk for track in genreless_tracks)

        indie_playlist = GenrePlaylist.objects.get(criteria=indie_criteria)
        assert indie_playlist.is_root
        indie_tracks_dict_by_position = indie_playlist.tracks_dict_by_position
        assert len(indie_tracks_dict_by_position) == 1
        assert indie_tracks_dict_by_position[1].uuid == indie_track_added_fourth.uuid
