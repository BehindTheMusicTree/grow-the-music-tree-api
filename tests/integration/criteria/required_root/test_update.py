from rest_framework import status
from the_music_tree_api_kit.exception.validation.FieldValidationErrorCode import FieldValidationErrorCode

from grow.genre_graph.models import GenreClassificationParent
from tests.integration.criteria.GenreTestCase import GenreTestCase
from tests.utils.song_graph import install_graph_from_parents


class TestCase(GenreTestCase):
    def test_rename_mainstream_pop_root_away_then_400_bad_request(self):
        root = self.model_fixture_factory.create_genre("Mainstream Pop")
        install_graph_from_parents()

        response = self._put_genre(root.uuid, data={"name": "Pop 2.0"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert self.bad_request_result_field_errors[0]["code"] == FieldValidationErrorCode.DEPENDENCY_MISSING
        root.refresh_from_db()
        assert root.name == "Mainstream Pop"

    def test_reparent_mainstream_pop_root_then_400_bad_request(self):
        other = self.model_fixture_factory.create_genre("Electronic", wikidata_id="Q9778")
        root = self.model_fixture_factory.create_genre("Mainstream Pop")
        install_graph_from_parents()

        response = self._put_genre(root.uuid, data={"parent": str(other.uuid)})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert self.bad_request_result_field_errors[0]["code"] == FieldValidationErrorCode.DEPENDENCY_MISSING
        assert not GenreClassificationParent.objects.filter(child_id=root.pk).exists()

    def test_update_unrelated_field_on_mainstream_pop_root_then_200_ok(self):
        root = self.model_fixture_factory.create_genre("Mainstream Pop")
        track = self.model_fixture_factory.create_song(
            "Strobe", genre=root, musicbrainz_recording_id="11111111-1111-4111-8111-111111111111"
        )
        install_graph_from_parents()

        response = self._put_genre(root.uuid, data={"essentialSongs": [str(track.uuid)]})

        assert response.status_code == status.HTTP_200_OK
        root.refresh_from_db()
        assert list(root.essential_songs.all()) == [track]
