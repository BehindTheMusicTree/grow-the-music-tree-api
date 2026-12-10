from rest_framework import status
from the_music_tree_api_kit.exception.validation.FieldValidationErrorCode import FieldValidationErrorCode
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel

from grow.model.criteria.children.genre.Genre import Genre
from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from tests.integration.criteria.GenreTestCase import GenreTestCase
from tests.utils.song_graph import install_graph_from_parents


class TestCase(GenreTestCase):
    def test_delete_graph_bound_root_genre_then_400_and_nothing_moves(self):
        genreless_track_added_first = self.model_fixture_factory.create_song(title="genreless first", genre=None)
        genreless_track_added_second = self.model_fixture_factory.create_song(title="genreless second", genre=None)

        rock_criteria = self.model_fixture_factory.create_genre(name="rock")
        indie_criteria = self.model_fixture_factory.create_genre(name="indie", parent=rock_criteria)

        self.model_fixture_factory.create_song(title="rock third", genre=rock_criteria)
        self.model_fixture_factory.create_song(title="indie fourth", genre=indie_criteria)
        self.model_fixture_factory.create_song(title="rock fifth", genre=rock_criteria)

        install_graph_from_parents()
        response = self._delete_genre(uuid=rock_criteria.uuid)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        [field_error] = self.bad_request_result_field_errors
        assert field_error["field"] == "genre"
        assert field_error["code"] == FieldValidationErrorCode.REFERENCE_INVALID
        assert "bound to the reference graph" in field_error["message"]

        assert Genre.objects.filter(pk=rock_criteria.pk).exists()
        assert Genre.objects.get(pk=indie_criteria.pk).parent_id == rock_criteria.pk

        genreless_playlist = GenrePlaylist.objects.get(user=None, criteria=None)
        assert list(
            TrackPlaylistRel.objects.filter(playlist=genreless_playlist)
            .order_by("track_id")
            .values_list("track_id", flat=True)
        ) == sorted(track.pk for track in [genreless_track_added_first, genreless_track_added_second])

    def test_delete_unbound_root_genre_with_child_then_204_and_child_becomes_root(self):
        rock_criteria = self.model_fixture_factory.create_genre(name="rock")
        indie_criteria = self.model_fixture_factory.create_genre(name="indie", parent=rock_criteria)

        response = self._delete_genre(uuid=rock_criteria.uuid)

        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert GenrePlaylist.objects.get(criteria=indie_criteria).is_root
