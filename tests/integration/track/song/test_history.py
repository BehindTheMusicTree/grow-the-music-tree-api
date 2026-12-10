from django.urls import reverse
from rest_framework import status

from tests.utils.AppApiClient import ADMIN_PSEUDO
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents, move_song_genre


class TestCase(AppTestCase):
    def test_history_returns_genre_changed_entry(self):
        rock = self.model_fixture_factory.create_genre(name="Rock")
        pop = self.model_fixture_factory.create_genre(name="Pop")
        track = self.model_fixture_factory.create_song(title="wech", genre=rock)
        install_graph_from_parents()
        move_song_genre(track, pop, actor=self.admin)

        response = self.api_client.get(path=reverse("song-detail", kwargs={"pk": track.uuid}) + "history/")

        assert response.status_code == status.HTTP_200_OK
        actions = [entry["action"] for entry in response.data]
        assert "genre_changed" in actions
        entry = next(entry for entry in response.data if entry["action"] == "genre_changed")
        assert entry["actor_pseudo"] == ADMIN_PSEUDO
        assert entry["old_value"] == "Rock"
        assert entry["new_value"] == "Pop"
