import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from grow.genre_graph.selection import _fits_id_array
from grow.genre_graph.service import reference_dataset, write_song_attributions
from grow.genre_graph.song_selection import select_genre_songs, song_counts
from grow.genre_selection_counts.projection import rebuild as rebuild_genre_selection_counts
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.song.Song import Song
from tests.integration.criteria.test_reference_graph import assignment_revision, payload
from tests.integration.genre_graph.test_grouped_counts_semantics import (
    NODE,
    PROVENANCE,
    three_songs_at_one_node,
)
from tests.integration.genre_graph.test_small_selection import songs
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.query_budget import QueryCounts

pytestmark = [pytest.mark.django_db(transaction=True)]

SONG_TABLES = (
    "grow_song",
    "the_music_tree_genre_kit_track",
    "the_music_tree_genre_kit_genregraphattribution",
)
SHAPE_QUERIES = [
    {},
    {"coverage": "genre_only"},
    {"coverage": "genre_and_subgenres", "subgenres": "regional"},
    {"coverage": "genre_and_subgenres", "subgenres": "extended"},
    {"coverage": "genre_and_subgenres", "subgenres": "restricted"},
]
SHAPES = [
    pytest.param(SHAPE_QUERIES[0], id="default"),
    pytest.param(SHAPE_QUERIES[1], id="genre_only"),
    pytest.param(SHAPE_QUERIES[2], id="regional"),
    pytest.param(SHAPE_QUERIES[3], id="extended"),
    pytest.param(SHAPE_QUERIES[4], id="restricted"),
]
GENRES = ["LOCAL:dub", "LOCAL:reggae"]
# Measured on the projection read path: 3 statements (genre_only) to 4 (with descendants), the base count (#844).
SCALAR_QUERY_BUDGET = 4


@pytest.mark.parametrize("shape", SHAPES)
def test_scalar_counts_do_not_scan_song_tables(songs, shape):
    # #844: no-artist scalar counts read the published projection, never the song or attribution tables.
    # Publish outside the capture, and clear the selection cache so the cold path is what gets measured.
    rebuild_genre_selection_counts()
    _fits_id_array.cache_clear()
    genre = Genre.objects.get(graph_node__identity="LOCAL:reggae")
    with CaptureQueriesContext(connection) as queries:
        response = APIClient().get(reverse("genre-selection-counts"), {"genre": str(genre.pk), **shape})
    assert response.status_code == 200, response.content
    statements = [query["sql"] for query in queries]
    scanned = [sql for sql in statements if any(re.search(rf"\b{table}\b", sql) for table in SONG_TABLES)]
    assert not scanned
    assert any("grow_genre_selection_count" in sql for sql in statements)


def test_scalar_counts_match_song_oracle(songs):
    # The oracle is the playback selection counted in Python, computed outside the request.
    rebuild_genre_selection_counts()
    client = APIClient()
    selections = [(Genre.objects.get(graph_node__identity=identity).pk, identity) for identity in GENRES]
    selections.append((None, "genreless"))
    for genre, label in selections:
        for shape in SHAPE_QUERIES:
            for country in ("FR", "US", None):
                headers = (
                    {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted", "HTTP_X_VIEWER_COUNTRY": country} if country else {}
                )
                if genre is None and shape:
                    # Genreless takes no coverage or subgenres (it is a 400 elsewhere).
                    continue
                params = {"genre": "genreless" if genre is None else str(genre), **shape}
                response = client.get(reverse("genre-selection-counts"), params, **headers)
                assert response.status_code == 200, (label, shape, country, response.content)
                selected = select_genre_songs(
                    Song.objects.filter(user__isnull=True),
                    genre=genre,
                    coverage=shape.get("coverage"),
                    subgenres=shape.get("subgenres"),
                )
                expected = song_counts(selected, country)
                actual = response.json()
                assert (actual["catalogueCount"], actual["playableCount"]) == (
                    expected["catalogue_count"],
                    expected["playable_count"],
                ), (label, shape, country)


@pytest.mark.parametrize("query", SHAPE_QUERIES)
def test_scalar_counts_query_count_is_constant_per_shape(three_songs_at_one_node, settings, query):
    # Data queries must not grow with the number of songs or descendants; a full scan would show as a per-row cost.
    rebuild_genre_selection_counts()
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    genre = Genre.objects.get(graph_node__identity=NODE)

    def count():
        with CaptureQueriesContext(connection) as queries:
            response = APIClient().get(
                reverse("genre-selection-counts"),
                {"genre": str(genre.pk), **query},
                HTTP_X_VIEWER_CONTEXT_TOKEN="trusted",
                HTTP_X_VIEWER_COUNTRY="FR",
            )
            assert response.status_code == 200
        return QueryCounts.from_queries(queries).assert_protocol(snapshot=True, vendor=connection.vendor)

    few = count()
    factory = ModelFixtureFactory(None)
    dataset = reference_dataset()
    for index in range(10):
        song = factory.create_song(f"extra {index}", None, youtube_video_id=f"extra{index:06d}")
        dataset = write_song_attributions(
            song_id=song.pk,
            attributions={NODE: [PROVENANCE]},
            expected_revision=dataset.revision,
            expected_membership_revision=dataset.membership_revision,
            expected_assignment_revision=assignment_revision(song.pk),
        )
    many = count()
    assert few == many, f"scalar counts issue data queries per song for {query}: {few} -> {many}"
    assert many <= SCALAR_QUERY_BUDGET, f"scalar counts {query}: {many} queries, budget {SCALAR_QUERY_BUDGET}"
