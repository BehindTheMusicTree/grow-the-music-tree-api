"""GET genres/tree/ is served from a cache keyed by the genre tree version token (#1056)."""

import json
import threading
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from djangorestframework_camel_case.render import CamelCaseJSONRenderer
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from grow.genre_graph.service import reference_dataset
from grow.genre_graph.song_selection import genre_tree
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.song.Song import Song
from grow.view.genre_tree import GENRE_TREE_PAYLOAD_VERSION
from tests.integration.criteria.test_reference_graph import import_graph, payload, reference_configuration
from tests.integration.genre_graph.test_small_selection import _genre, songs
from tests.utils.query_budget import QueryCounts

pytestmark = [pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def empty_cache():
    cache.clear()
    yield
    cache.clear()


def _get(**headers):
    return APIClient().get(reverse("genre-tree"), **headers)


@contextmanager
def _nothing_built():
    """Fails the request if it runs the tree queries or the render."""
    with (
        patch("grow.view.genre_tree.genre_tree", side_effect=AssertionError("must not read the tree")),
        patch.object(CamelCaseJSONRenderer, "render", side_effect=AssertionError("must not render")),
    ):
        yield


def _data_queries(queries):
    return QueryCounts.from_queries(queries.captured_queries).assert_protocol(snapshot=True, vendor=connection.vendor)


def test_hit_serves_the_stored_bytes_without_building(songs):
    first = _get()

    with _nothing_built(), CaptureQueriesContext(connection) as queries:
        second = _get()

    assert second.status_code == 200, second.content
    assert (second.content, second["ETag"]) == (first.content, first["ETag"])
    assert second["Content-Type"] == first["Content-Type"] == "application/json"
    assert second["Cache-Control"] == first["Cache-Control"] == "no-cache"
    assert _data_queries(queries) == 2


def test_matching_validator_answers_304_without_reading_the_cache(songs):
    initial = _get()
    etag = initial["ETag"]
    cache.clear()

    with _nothing_built(), patch("grow.view.genre_tree.cache.get", side_effect=AssertionError("must not read")):
        for validator in (etag, f"W/{etag}", f'"other", {etag}', "*"):
            with CaptureQueriesContext(connection) as queries:
                response = _get(HTTP_IF_NONE_MATCH=validator)
            assert response.status_code == 304, validator
            assert response.content == b""
            assert (response["ETag"], response["Cache-Control"]) == (etag, "no-cache")
            assert _data_queries(queries) == 2


def test_cached_body_is_the_uncached_rendering(songs):
    dub = _genre("LOCAL:dub")
    Genre.objects.filter(pk=dub.pk).update(_name="Dub é  ")
    expected = CamelCaseJSONRenderer().render(genre_tree(reference_dataset().revision), "application/json", {})

    miss, hit = _get(), _get()

    assert miss.content == hit.content == expected


def test_indented_rendering_has_its_own_etag_and_is_not_stored(songs):
    compact = _get()

    indented = _get(HTTP_ACCEPT="application/json; indent=2")

    assert indented.content != compact.content
    assert json.loads(indented.content) == json.loads(compact.content)
    assert indented["ETag"] != compact["ETag"]
    assert _get(HTTP_ACCEPT="application/json; indent=2", HTTP_IF_NONE_MATCH=indented["ETag"]).status_code == 304
    with _nothing_built():
        assert _get().content == compact.content


def _rename(payload):
    Genre.objects.update_instance(_genre("LOCAL:french-dub"), actor=None, name="Renamed french dub")


def _reparent(payload):
    Genre.objects.update_instance(_genre("LOCAL:french-dub"), actor=None, parent=_genre("LOCAL:jamaica"))


def _view_count(payload):
    Song.objects.filter(membership_genre__genre_graph_id="LOCAL:french-dub").update(youtube_view_count=250)


def _publication(payload):
    node = next(node for node in payload["nodes"] if node["id"] == "LOCAL:french-dub")
    node["name"] = "Published french dub"
    import_graph(payload, revision=reference_dataset().revision)


@pytest.mark.parametrize("write", [_rename, _reparent, _view_count, _publication])
def test_write_gives_a_new_body_and_etag(songs, payload, write):
    initial = _get()

    write(payload)

    response = _get(HTTP_IF_NONE_MATCH=initial["ETag"])
    assert response.status_code == 200, response.content
    assert response["ETag"] != initial["ETag"]
    assert response.content != initial.content
    assert _get().content == response.content


def test_response_is_one_snapshot_when_a_write_commits_while_building(songs):
    dub = _genre("LOCAL:dub")

    def rename():
        try:
            Genre.objects.filter(pk=dub.pk).update(_name="Renamed meanwhile")
        finally:
            connection.close()

    def build_after_rename(revision):
        writer = threading.Thread(target=rename)
        writer.start()
        writer.join()
        return genre_tree(revision)

    with patch("grow.view.genre_tree.genre_tree", side_effect=build_after_rename):
        during = _get()
    after = _get(HTTP_IF_NONE_MATCH=during["ETag"])

    assert b"Renamed meanwhile" not in during.content
    assert b"Renamed meanwhile" in after.content
    assert after["ETag"] != during["ETag"]


def test_missing_reference_graph_wins_over_a_cached_tree(songs):
    initial = _get()

    error = ValidationError({"graph": "no graph"})
    with patch("grow.view.genre_tree.require_reference_graph", side_effect=error):
        response = _get(HTTP_IF_NONE_MATCH=initial["ETag"])

    assert response.status_code == 400
    assert "graph" in response.json()["details"]["fieldErrors"]


def test_payload_shape_is_tied_to_its_version(songs):
    """A change of shape must bump GENRE_TREE_PAYLOAD_VERSION, or clients keep getting 304 for the old one."""
    tree = genre_tree(reference_dataset().revision)

    assert (GENRE_TREE_PAYLOAD_VERSION, list(tree), list(tree["nodes"][0]), list(tree["edges"][0])) == (
        1,
        ["revision", "nodes", "edges"],
        [
            "uuid",
            "tree_name",
            "root_id",
            "scene",
            "is_unaccepted_root",
            "tmt_id",
            "side",
            "is_umbrella",
            "wikidata_id",
            "views_count",
            "display_parent_id",
            "name",
            "classification_root_id",
        ],
        ["parent_id", "child_id", "type"],
    )
