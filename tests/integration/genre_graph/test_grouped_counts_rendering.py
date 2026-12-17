import djangorestframework_camel_case.render as camel_render
import pytest
from django.urls import reverse
from djangorestframework_camel_case.render import CamelCaseJSONRenderer
from rest_framework.test import APIClient

from grow.genre_selection_counts.projection import rebuild as rebuild_genre_selection_counts
from tests.integration.criteria.test_reference_graph import payload
from tests.integration.genre_graph.test_grouped_counts_semantics import (
    TRUSTED,
    three_songs_at_one_node,
)

pytestmark = [pytest.mark.django_db(transaction=True)]

ARTIST = "d1542f09-9cc1-4377-a041-eed78038b532"


def _legacy_body(response):
    # The pre-#846 renderer: recursive camelCase over the same response data.
    return CamelCaseJSONRenderer().render(
        response.data, "application/json", {"response": response, "request": response.wsgi_request}
    )


@pytest.mark.parametrize("query", [{}, {"artist": ARTIST}], ids=["global", "artist"])
@pytest.mark.parametrize("country", [None, "FR"], ids=["unknown", "fr"])
def test_body_matches_the_camel_case_renderer(three_songs_at_one_node, settings, query, country):
    rebuild_genre_selection_counts()
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    headers = dict(TRUSTED)
    if country:
        headers["HTTP_X_VIEWER_COUNTRY"] = country
    response = APIClient().get(reverse("genre-grouped-selection-counts"), query, **headers)
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "application/json"
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.headers["X-Playback-Country"] == (country or "unknown")
    assert response.content == _legacy_body(response)


def test_genreless_row_and_key_order_on_the_wire(three_songs_at_one_node, settings):
    rebuild_genre_selection_counts()
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    response = APIClient().get(reverse("genre-grouped-selection-counts"), **TRUSTED)
    last = response.json()["results"][-1]
    assert last.keys() == {"genreId", "catalogueCount", "playableCount"}
    assert last["genreId"] is None
    assert response.content.startswith(b'{"results":[{"genreId":')


def test_unsupported_accept_is_refused(three_songs_at_one_node, settings):
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    response = APIClient().get(reverse("genre-grouped-selection-counts"), HTTP_ACCEPT="text/html", **TRUSTED)
    assert response.status_code == 406


def test_grouped_results_are_not_camelized_recursively(three_songs_at_one_node, settings, monkeypatch):
    rebuild_genre_selection_counts()
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    # The #846 regression: a successful grouped read must not walk its 6,261 rows through camelize.
    calls = []
    original = camel_render.camelize

    def spy(data, *args, **kwargs):
        if isinstance(data, dict) and "results" in data:
            calls.append(data)
        return original(data, *args, **kwargs)

    monkeypatch.setattr(camel_render, "camelize", spy)
    response = APIClient().get(reverse("genre-grouped-selection-counts"), **TRUSTED)
    assert response.status_code == 200
    assert calls == []
