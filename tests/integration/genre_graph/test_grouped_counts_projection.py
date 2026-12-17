from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Event
from uuid import uuid4

import pytest
from django.db import connection
from django.urls import reverse
from rest_framework.test import APIClient

from grow.genre_graph.service import reference_dataset, write_song_attributions
from grow.genre_selection_counts import projection
from grow.genre_selection_counts import sql_v1 as sql
from grow.genre_selection_counts.models import GenreSelectionState
from grow.genre_selection_counts.reader import GenreSelectionCountsUnavailable, projected_selection_counts
from grow.model.criteria.children.genre.Genre import Genre
from grow.projection.fingerprint import fingerprint_from_definitions
from tests.integration.criteria.test_reference_graph import assignment_revision, payload
from tests.integration.genre_graph.test_grouped_counts_semantics import (
    NODE,
    PROVENANCE,
    three_songs_at_one_node,
)
from tests.utils.ModelFixtureFactory import ModelFixtureFactory

# The view module name is CamelCase, so it is loaded by name rather than aliased on import.
genre_viewset_module = import_module("grow.view.viewset.model.criteria.children.genre.GenreViewSet")

pytestmark = [pytest.mark.django_db(transaction=True)]


@pytest.fixture
def published(three_songs_at_one_node):
    # Explicit publication: a request never builds the projection, so unbuilt cases must start from a built one.
    projection.rebuild()
    return three_songs_at_one_node


def _grouped(**query):
    return APIClient().get(reverse("genre-grouped-selection-counts"), query)


def _assert_unavailable(response):
    assert response.status_code == 503
    assert response.json()["details"]["code"] == "genre_selection_counts_unavailable"


def test_published_projection_serves_grouped_counts(published):
    assert _grouped().status_code == 200


@pytest.mark.parametrize(
    "unbuild",
    [
        lambda: GenreSelectionState.objects.update(ready=False),
        lambda: GenreSelectionState.objects.all().delete(),
    ],
    ids=["not-ready", "no-state-row"],
)
def test_unbuilt_projection_refuses_grouped_counts(published, unbuild):
    unbuild()
    _assert_unavailable(_grouped())


def test_stale_fingerprint_refuses_grouped_counts(published):
    GenreSelectionState.objects.update(fingerprint="outdated")
    _assert_unavailable(_grouped())


def test_artist_counts_do_not_depend_on_the_projection(published):
    GenreSelectionState.objects.update(ready=False)
    assert _grouped(artist=str(uuid4())).status_code == 200


def _scalar(**query):
    genre = Genre.objects.get(graph_node__identity=NODE)
    return APIClient().get(reverse("genre-selection-counts"), {"genre": str(genre.pk), **query})


SCALAR_SCOPE = {"coverage": "genre_and_subgenres", "subgenres": "extended"}


@pytest.mark.parametrize("query", [{}, SCALAR_SCOPE], ids=["default", "extended"])
def test_published_projection_serves_scalar_counts(published, query):
    assert _scalar(**query).status_code == 200


@pytest.mark.parametrize(
    "unbuild",
    [
        lambda: GenreSelectionState.objects.update(ready=False),
        lambda: GenreSelectionState.objects.all().delete(),
    ],
    ids=["not-ready", "no-state-row"],
)
def test_unbuilt_projection_refuses_scalar_counts(published, unbuild):
    unbuild()
    _assert_unavailable(_scalar(**SCALAR_SCOPE))


def test_stale_fingerprint_refuses_scalar_counts(published):
    GenreSelectionState.objects.update(fingerprint="outdated")
    _assert_unavailable(_scalar())


def test_empty_selection_is_zero_only_from_a_built_projection(published):
    # An empty selection sums over no nodes, but it still reads the readiness check: never a zero from an unbuilt table.
    assert projected_selection_counts(node_ids=set(), country=None) == (0, 0)
    GenreSelectionState.objects.update(ready=False)
    with pytest.raises(GenreSelectionCountsUnavailable):
        projected_selection_counts(node_ids=set(), country=None)


def test_invalid_scalar_scope_is_rejected_before_the_projection(published):
    GenreSelectionState.objects.update(ready=False)
    assert _scalar(coverage="bogus").status_code == 400


def test_artist_scalar_counts_do_not_depend_on_the_projection(published):
    GenreSelectionState.objects.update(ready=False)
    assert _scalar(artist=str(uuid4())).status_code == 200


def test_fingerprint_from_definitions_matches_the_stored_digest():
    with connection.cursor() as cursor:
        definitions = []
        for function in sql.FUNCTIONS:
            cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [function])
            definitions.append(cursor.fetchone()[0])
        expected = projection.current_fingerprint(cursor)
    digest = fingerprint_from_definitions(columns=sql.COLUMNS, projection=sql.PROJECTION, definitions=definitions)
    assert digest == expected
    changed = [*definitions[:-1], definitions[-1] + " "]
    assert fingerprint_from_definitions(columns=sql.COLUMNS, projection=sql.PROJECTION, definitions=changed) != expected


def _node_counts(response):
    genre_id = str(Genre.objects.get(graph_node__identity=NODE).pk)
    (row,) = [row for row in response.json()["results"] if row["genreId"] == genre_id]
    return row["catalogueCount"], row["playableCount"]


def test_grouped_counts_answer_from_one_snapshot_across_a_commit(three_songs_at_one_node, monkeypatch):
    # The response reads its dataset, then pauses; a second connection commits an attribution. The paused response must
    # keep the revision and buckets of its snapshot; the next request sees the commit.
    projection.rebuild()
    dataset = reference_dataset()
    late = ModelFixtureFactory(None).create_song("late", None, youtube_video_id="concurrent1")
    read_done = Event()
    committed = Event()
    original = genre_viewset_module.projected_exact_counts

    def read_then_wait(*, country):
        read_done.set()
        assert committed.wait(timeout=30), "the writer never committed"
        return original(country=country)

    def write():
        try:
            assert read_done.wait(timeout=30), "the request never read the dataset"
            write_song_attributions(
                song_id=late.pk,
                attributions={NODE: [PROVENANCE]},
                expected_revision=dataset.revision,
                expected_membership_revision=dataset.membership_revision,
                expected_assignment_revision=assignment_revision(late.pk),
            )
        finally:
            connection.close()
            committed.set()

    monkeypatch.setattr(genre_viewset_module, "projected_exact_counts", read_then_wait)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(write)
        first = APIClient().get(reverse("genre-grouped-selection-counts"))
        future.result(timeout=30)
    assert first.status_code == 200
    assert first["X-Genre-Graph-Revision"] == str(dataset.revision)
    assert first["X-Genre-Membership-Revision"] == str(dataset.membership_revision)
    assert _node_counts(first) == (3, 2)

    second = APIClient().get(reverse("genre-grouped-selection-counts"))
    assert second.status_code == 200
    assert second["X-Genre-Membership-Revision"] != str(dataset.membership_revision)
    assert _node_counts(second) == (4, 3)
