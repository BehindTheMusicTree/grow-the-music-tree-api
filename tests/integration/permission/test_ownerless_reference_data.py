from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import FieldDoesNotExist
from django.db import IntegrityError
from django.urls import reverse
from rest_framework import status

from grow.model.album.Album import Album
from grow.model.artist.Artist import Artist
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.Criteria import Criteria
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from grow.model.history.HistoryEntry import HistoryEntry
from grow.model.play.Play import Play
from tests.integration.permission.test_google_id_token_auth import VERIFY, VIEWER_CLAIMS
from tests.utils.AppTestCase import AppTestCase


class TestCase(AppTestCase):
    def test_anonymous_get_then_canonical_rows(self):
        self.model_fixture_factory.create_genre(name="Rock")
        self.api_client.credentials()

        response = self.api_client.get(path=reverse("genre-list"))

        assert response.status_code == status.HTTP_200_OK
        assert "Rock" in response.content.decode()

    def test_admin_write_then_ownerless_row(self):
        parent = self.model_fixture_factory.create_genre("Music", wikidata_id="Q1")

        response = self.api_client.post(path=reverse("genre-list"), data={"name": "Rock", "parent": str(parent.uuid)})

        assert response.status_code == status.HTTP_201_CREATED
        assert Genre.objects.get(name="Rock").user is None

    def test_google_sign_in_then_user_keyed_by_sub(self):
        self.api_client.credentials(HTTP_AUTHORIZATION="Bearer some-token")
        with patch(VERIFY, return_value=VIEWER_CLAIMS):
            self.api_client.get(path=reverse("genre-list"))
            self.api_client.get(path=reverse("genre-list"))

        user = User.objects.get(username=VIEWER_CLAIMS["sub"])
        assert user.email == VIEWER_CLAIMS["email"]

    def test_duplicate_canonical_name_then_integrity_error(self):
        self.model_fixture_factory.create_genre(name="Rock")

        with self.assertRaises(IntegrityError):
            self.model_fixture_factory.create_genre(name="Rock")

    def test_genre_has_no_owner_field(self):
        with self.assertRaises(FieldDoesNotExist):
            Genre._meta.get_field("user")

    def test_catalogue_models_have_no_owner_field(self):
        for model in (Criteria, Artist, Album, CurationEntry, GenreEdgeRule, HistoryEntry, Play):
            with self.subTest(model=model.__name__), self.assertRaises(FieldDoesNotExist):
                model._meta.get_field("user")
