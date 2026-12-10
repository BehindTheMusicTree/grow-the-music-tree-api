from django.urls import reverse
from rest_framework import status

from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents


class TestCase(AppTestCase):
    def test_retrieve_genre_playlist_returns_tracks_count(self):
        rock_criteria = self.model_fixture_factory.create_genre(name="rock")
        playlist = GenrePlaylist.objects.get(criteria=rock_criteria)

        response = self.api_client.get(path=reverse("genre-playlist-detail", kwargs={"pk": playlist.uuid}))

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["tracksCount"] == 0
        assert "trackPlaylistRelations" not in response.json()

    def test_genre_detail_reflects_a_count_change_after_a_cached_read(self):
        rock = self.model_fixture_factory.create_genre(name="rock")
        path = reverse("genre-detail", kwargs={"pk": rock.uuid})
        assert self.api_client.get(path).json()["tracksCount"] == 0

        self.model_fixture_factory.create_song(title="Song", genre=rock)
        install_graph_from_parents()

        assert self.api_client.get(path).json()["tracksCount"] == 1
