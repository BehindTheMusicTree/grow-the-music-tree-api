import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient
from the_music_tree_genre_kit.genre_graph.models import GenreGraphAccess

from grow.genre_graph.service import reference_dataset, write_song_attributions
from grow.genre_selection_counts.projection import rebuild as rebuild_genre_selection_counts
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.song.Song import Song
from tests.integration.criteria.test_reference_graph import assignment_revision, import_graph, payload
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.query_budget import QueryCounts

pytestmark = [pytest.mark.django_db(transaction=True)]

PROVENANCE = {"decisionId": "test", "source": "fixture", "rationale": "Explicit test assignment"}
NODE = "LOCAL:dub"
TRUSTED = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted"}


@pytest.fixture
def three_songs_at_one_node(payload):
    # #827 characterization: three public songs at one active node, one per playability rule.
    factory = ModelFixtureFactory(None)
    songs = [
        factory.create_song("unrestricted", None, youtube_video_id="unrestrict0"),
        factory.create_song(
            "allowed fr only",
            None,
            youtube_video_id="allowedfr01",
            youtube_region_restriction={"mode": "allowed", "countries": ["FR"]},
        ),
        factory.create_song("no video", None, youtube_video_id=None),
    ]
    dataset = import_graph(payload)
    for song in songs:
        dataset = write_song_attributions(
            song_id=song.pk,
            attributions={NODE: [PROVENANCE]},
            expected_revision=dataset.revision,
            expected_membership_revision=dataset.membership_revision,
            expected_assignment_revision=assignment_revision(song.pk),
        )
    return songs


def _counts(client, country=None, trusted=True):
    headers = dict(TRUSTED) if trusted else {}
    if country:
        headers["HTTP_X_VIEWER_COUNTRY"] = country
    response = client.get(reverse("genre-grouped-selection-counts"), **headers)
    assert response.status_code == 200
    genre_id = str(Genre.objects.get(graph_node__identity=NODE).pk)
    rows = [row for row in response.json()["results"] if row["genreId"] == genre_id]
    assert len(rows) == 1, response.json()
    return rows[0]["catalogueCount"], rows[0]["playableCount"]


@pytest.mark.parametrize(
    ("country", "trusted", "expected"),
    [
        (None, False, (3, 2)),
        ("FR", True, (3, 2)),
        ("US", True, (3, 1)),
        # An untrusted header is ignored, so it counts as unknown.
        ("US", False, (3, 2)),
    ],
)
def test_grouped_counts_for_one_node_follow_region_rules(three_songs_at_one_node, settings, country, trusted, expected):
    rebuild_genre_selection_counts()
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    assert _counts(APIClient(), country=country, trusted=trusted) == expected


GROUPED_QUERY_BUDGET = 4


@pytest.mark.parametrize("artist", [None, "artist"])
def test_grouped_counts_aggregate_the_closure_in_sql(three_songs_at_one_node, artist):
    # #845: the closure is rolled up by one SQL statement, never by loading access rows or songs into Python.
    rebuild_genre_selection_counts()
    query = {}
    if artist:
        query["artist"] = str(ModelFixtureFactory(None).create_artist("Rollup artist").pk)
    with CaptureQueriesContext(connection) as queries:
        response = APIClient().get(reverse("genre-grouped-selection-counts"), query)
    assert response.status_code == 200
    statements = [statement["sql"] for statement in queries.captured_queries]
    rollups = [sql for sql in statements if GenreGraphAccess._meta.db_table in sql]
    assert len(rollups) == 1, rollups
    assert "unnest(" in rollups[0] and "GROUP BY" in rollups[0]
    # The artist filter still counts exact buckets from songs (#847); only the global read is served by the projection.
    if not artist:
        assert not any(Song._meta.db_table in sql for sql in statements if sql is not rollups[0])


def test_grouped_counts_query_count_is_constant_and_within_budget(three_songs_at_one_node, payload, settings):
    rebuild_genre_selection_counts()
    # Trusted-country path too: its region lookup must not add queries per song.
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    trusted_country = {**TRUSTED, "HTTP_X_VIEWER_COUNTRY": "FR"}

    def count():
        with CaptureQueriesContext(connection) as queries:
            response = APIClient().get(reverse("genre-grouped-selection-counts"), **trusted_country)
            assert response.status_code == 200
            assert response["X-Playback-Country"] == "FR", "the trusted country must reach the region path"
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
    assert few == many, f"grouped counts issue data queries per song: {few} -> {many}"
    assert many == GROUPED_QUERY_BUDGET, f"grouped counts: {many} queries, budget {GROUPED_QUERY_BUDGET}"
