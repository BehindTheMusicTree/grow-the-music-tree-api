from unittest.mock import patch

from django.conf import settings
from django.urls import reverse
from rest_framework import status

from tests.integration.permission.test_google_id_token_auth import VERIFY, VIEWER_CLAIMS
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_song_graph


class TestCase(AppTestCase):
    def _graph_import(self):
        return self.api_client.post(path=reverse("reference-graph-import-runs"), data={}, format="json")

    def _songs_import(self):
        genre = self.model_fixture_factory.create_genre("Rock")
        dataset = install_song_graph({genre: []})
        dataset.refresh_from_db()
        data = {
            "graph_revision": str(dataset.revision),
            "membership_revision": str(dataset.membership_revision),
            "expected_parts": {"songs": 1, "assignments": 1},
        }
        return self.api_client.post(path=reverse("song-list") + "songs/import-runs/", data=data, format="json")

    def _use_api_key(self):
        self.api_client.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)

    def test_api_key_songs_import_run_then_201(self):
        self._use_api_key()

        assert self._songs_import().status_code == status.HTTP_201_CREATED

    def test_api_key_other_write_then_403(self):
        self._use_api_key()

        response = self.api_client.post(path=reverse("genre-list"), data={"name": "Rock"})

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert response.json()["details"]["code"] == "permission_denied"

    def test_viewer_token_imports_then_403(self):
        self.api_client.credentials(HTTP_AUTHORIZATION="Bearer some-token")
        with patch(VERIFY, return_value=VIEWER_CLAIMS):
            responses = [self._graph_import(), self._songs_import()]

        assert [r.status_code for r in responses] == [status.HTTP_403_FORBIDDEN] * 2

    def test_anonymous_imports_then_401(self):
        self.api_client.credentials()

        responses = [self._graph_import(), self._songs_import()]

        assert [r.status_code for r in responses] == [status.HTTP_401_UNAUTHORIZED] * 2
        assert {r.json()["details"]["code"] for r in responses} == {"authentication_required"}

    def test_api_key_artists_import_run_then_201(self):
        self._use_api_key()

        assert self.api_client.post(path=reverse("artist-list") + "import-runs/").status_code == status.HTTP_201_CREATED
