from contextlib import contextmanager
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient
from the_music_tree_genre_kit.genre_graph import storage

from grow.authentication.ApiKeyAuthentication import CURATION_BOT_USERNAME
from grow.authentication.Principal import Principal
from grow.model.criteria.children.genre.Genre import Genre
from grow.view.throttle.SongsListThrottle import SongsListThrottle
from tests.integration.genre_graph.test_small_selection import payload, songs
from tests.utils.AppApiClient import AppApiClient

pytestmark = [pytest.mark.django_db(transaction=True)]

CLIENT_A = "192.0.2.10"
CLIENT_B = "192.0.2.20"


@pytest.fixture(autouse=True)
def two_per_minute():
    cache.clear()
    with patch.dict(SongsListThrottle.THROTTLE_RATES, {"songs-list": "2/min"}):
        yield
    cache.clear()


def _genre_uuid() -> str:
    return str(Genre.objects.get(graph_node__identity="LOCAL:dub").pk)


def _list(client, genre, remote_addr=None):
    extra = {} if remote_addr is None else {"REMOTE_ADDR": remote_addr}
    return client.get(reverse("song-list"), {"genre": genre, "with_total": "false"}, **extra)


def _selection(client, genre, remote_addr=None):
    extra = {} if remote_addr is None else {"REMOTE_ADDR": remote_addr}
    return client.get(reverse("song-selection"), {"genre": genre}, **extra)


def _exhaust_anonymous(remote_addr: str, genre: str) -> None:
    client = APIClient()
    assert _list(client, genre, remote_addr).status_code == status.HTTP_200_OK
    assert _selection(client, genre, remote_addr).status_code == status.HTTP_200_OK
    assert _list(client, genre, remote_addr).status_code == status.HTTP_429_TOO_MANY_REQUESTS


def test_anonymous_list_and_selection_share_one_budget(songs):
    genre = _genre_uuid()
    client = APIClient()

    assert _list(client, genre).status_code == status.HTTP_200_OK
    assert _selection(client, genre).status_code == status.HTTP_200_OK
    refused = _list(client, genre)

    assert refused.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert int(refused["Retry-After"]) > 0


def test_refused_request_never_enters_the_graph_read(songs, monkeypatch):
    genre = _genre_uuid()
    client = APIClient()
    _list(client, genre)
    _selection(client, genre)
    entered = []

    real = storage.graph_read_transaction

    @contextmanager
    def spy(**kwargs):
        entered.append(kwargs)
        with real(**kwargs) as dataset:
            yield dataset

    monkeypatch.setattr("grow.view.viewset.model.song.SongViewSet.graph_read_transaction", spy)

    assert _list(client, genre).status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert entered == []


def test_second_anonymous_client_keeps_its_own_budget(songs):
    genre = _genre_uuid()
    _exhaust_anonymous(CLIENT_A, genre)

    assert _list(APIClient(), genre, CLIENT_B).status_code == status.HTTP_200_OK


def test_song_search_keeps_its_own_budget(songs):
    genre = _genre_uuid()
    _exhaust_anonymous(CLIENT_A, genre)

    # A 400 proves the search throttle let the request through to validation (q is too short).
    response = APIClient().get(reverse("song-search"), {"q": "a"}, REMOTE_ADDR=CLIENT_A)

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_admin_is_not_throttled(songs):
    genre = _genre_uuid()
    admin = AppApiClient()

    codes = [_list(admin, genre).status_code for _ in range(4)] + [_selection(admin, genre).status_code]

    assert codes == [status.HTTP_200_OK] * 5


def test_detail_and_write_actions_are_not_throttled(songs):
    genre = _genre_uuid()
    _exhaust_anonymous(CLIENT_A, genre)
    anonymous = APIClient()

    detail = anonymous.get(reverse("song-detail", kwargs={"pk": songs["dub"].uuid}), REMOTE_ADDR=CLIENT_A)
    write = anonymous.delete(reverse("song-detail", kwargs={"pk": songs["dub"].uuid}), REMOTE_ADDR=CLIENT_A)

    assert detail.status_code == status.HTTP_200_OK
    # Writes keep their permission answer (401 for anonymous), not the list budget.
    assert write.status_code == status.HTTP_401_UNAUTHORIZED


def test_authenticated_identities_have_separate_budgets(songs):
    genre = _genre_uuid()
    pipeline = APIClient()
    pipeline.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)
    User.objects.get_or_create(username=CURATION_BOT_USERNAME)
    curator = APIClient()
    curator.credentials(HTTP_X_API_KEY=settings.CURATION_API_KEY)
    viewer = APIClient()
    viewer.force_authenticate(
        user=User.objects.create(username="viewer-sub"),
        token=Principal(role="viewer", email=None, sub="viewer-sub"),
    )

    for client in (pipeline, viewer):
        assert _list(client, genre).status_code == status.HTTP_200_OK
        assert _selection(client, genre).status_code == status.HTTP_200_OK
        assert _list(client, genre).status_code == status.HTTP_429_TOO_MANY_REQUESTS

    # Each identity is exhausted above; the curator bot (a separate user) and the anonymous client still pass.
    assert _list(curator, genre).status_code == status.HTTP_200_OK
    assert _list(APIClient(), genre, CLIENT_B).status_code == status.HTTP_200_OK
