import json
import os
import time
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.urls import reverse
from rest_framework import status
from the_music_tree_genre_kit.criteria.CriteriaSide import CriteriaSide
from the_music_tree_genre_kit.criteria.CriteriaTreeName import CriteriaTreeName

from grow.artist.bulk_import.merge import WRITTEN_MODELS as ARTIST_MERGE_MODELS
from grow.artist_selection_counts.projection import rebuild as rebuild_artist_selection_counts
from grow.artist_song.rebuild import is_current as artist_song_is_current
from grow.artist_song.rebuild import rebuild_artist_song
from grow.bulk_import.analyze import tables
from grow.genre_graph.bulk_import.merge import GRAPH_REVISION_MODELS
from grow.genre_graph.models import ClassificationEdgeType, GenreClassificationParent, GenreClosure
from grow.genre_selection_counts.projection import rebuild as rebuild_genre_selection_counts
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.song.Song import Song
from grow.model.song_search.SongSearchState import SongSearchState
from grow.song_search.rebuild import rebuild_song_search
from grow.track.bulk_import.merge import WRITTEN_MODELS as SONG_MERGE_MODELS
from perf.curation_export import record_graph_export
from perf.gold_graph import (
    SONGS,
    assignments_part,
    import_body,
    load_graph,
    load_songs,
    resolve_songs,
    run_body,
    songs_part,
)
from perf.region_fixture import seed_region_snapshot
from tests.utils.AppApiClient import AppApiClient

# Prod Gold exports from the-music-tree-pipelines, pinned so SLOs are measured against fixed data. Refresh: README.


def _timed(label: str, request):
    start = time.perf_counter()
    response = request()
    assert response.status_code in (status.HTTP_200_OK, status.HTTP_201_CREATED, status.HTTP_202_ACCEPTED), (
        response.content[:500]
    )
    print(f"\nimport {label:<38} {(time.perf_counter() - start) * 1000:8.0f}ms")
    return response


def _seed() -> None:
    # Same order, auth and protocol as the nightly sync: songs bind to the genres the graph import created.
    client = AppApiClient()
    client.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)
    graph = load_graph()
    record_graph_export(graph)
    started = _timed(
        "reference graph (queue+merge)",
        lambda: client.post(reverse("reference-graph-import-runs"), import_body(graph), format="json"),
    )
    task_id = started.json()["taskId"]
    status_url = reverse("genre-list") + f"graph/import/{task_id}/status/"
    start = time.perf_counter()
    while (polled := client.get(status_url).json())["status"] not in ("success", "failure"):
        assert time.perf_counter() - start < 1800, polled
        time.sleep(1)
    assert polled["status"] == "success", polled
    print(f"\nimport {'reference graph (merge)':<38} {(time.perf_counter() - start) * 1000:8.0f}ms")
    revisions = polled["result"]
    songs = load_songs()
    resolved = resolve_songs(graph, songs)
    runs = reverse("song-list") + "songs/import-runs/"
    run_id = client.post(runs, run_body(revisions), format="json").data["run_id"]
    for stream, part in (("songs", songs_part(songs)), ("assignments", assignments_part(resolved))):
        _timed(
            f"{stream} (part)",
            lambda stream=stream, part=part: client.put(
                f"{runs}{run_id}/parts/0/" if stream == "songs" else f"{runs}{run_id}/assignments/parts/0/",
                part,
                format=None,
                content_type="application/x-ndjson",
                HTTP_CONTENT_ENCODING="gzip",
            ),
        )
    _timed(f"{SONGS} (commit)", lambda: client.post(f"{runs}{run_id}/commit/"))


def _genres_by_playable_songs() -> list[tuple[UUID, int]]:
    """Genres with the number of playable songs in their subtree, largest first."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT c.ancestor_id, count(*) FROM {GenreClosure._meta.db_table} c "
            f"JOIN {Song._meta.db_table} s ON s.genre_id = c.descendant_id "
            "WHERE c.scope = 'extended' AND s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL "
            "GROUP BY c.ancestor_id ORDER BY count(*) DESC, c.ancestor_id"
        )
        return cursor.fetchall()


def largest_genre() -> Genre:
    return Genre.objects.get(pk=_genres_by_playable_songs()[0][0])


def _published_parents(child_ids: list[UUID]) -> dict[UUID, UUID]:
    """The published classification parent of each global genre among `child_ids` that an admin reparent can restore."""
    links = GenreClassificationParent.objects.filter(
        type=ClassificationEdgeType.CLASSIFICATION,
        child_id__in=child_ids,
        child__tree_name=CriteriaTreeName.GLOBAL,
        child__graph_node__is_overview=False,
        parent__tree_name=CriteriaTreeName.GLOBAL,
        parent__graph_node__is_overview=False,
    )
    return dict(links.values_list("child_id", "parent_id"))


def mid_size_genre(*, exclude: Genre) -> Genre:
    ids = [genre_id for genre_id, songs in _genres_by_playable_songs() if songs >= 200 and genre_id != exclude.pk]
    # A pop-side genre can't move under a root that already has a pop child, which would make the move invalid.
    return (
        Genre.objects.filter(pk__in=_published_parents(ids)).exclude(side=CriteriaSide.POP).order_by("_name", "pk")[0]
    )


def published_parent(genre: Genre) -> Genre:
    return Genre.objects.get(pk=_published_parents([genre.pk])[genre.pk])


def _assert_imports_analyzed() -> None:
    """
    Fails when an import left a filled table without planner statistics. Rounds would then measure plans picked on
    pre-import row counts until autoanalyze catches up (round 1 at 6x round 2 on one scenario), not the code.
    """
    unanalyzed = []
    with connection.cursor() as cursor:
        for table in tables((*GRAPH_REVISION_MODELS, *SONG_MERGE_MODELS, *ARTIST_MERGE_MODELS)):
            cursor.execute(
                f"SELECT EXISTS (SELECT 1 FROM {table}) AND NOT EXISTS ("
                "SELECT 1 FROM pg_stats WHERE schemaname = current_schema() AND tablename = %s)",
                [table],
            )
            if cursor.fetchone()[0]:
                unanalyzed.append(table)
    if unanalyzed:
        raise RuntimeError(f"seeded tables without planner statistics: {', '.join(unanalyzed)}")


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        if not Genre.objects.exists():  # --reuse-db keeps the seed across runs
            _seed()
            _assert_imports_analyzed()
        rebuild_genre_selection_counts(if_stale=True)
        rebuild_artist_selection_counts(if_stale=True)
        seed_region_snapshot()
        # Checked apart from the seed: a database reused from before song search existed still needs its first build.
        if not SongSearchState.load().ready:
            start = time.perf_counter()
            rows = rebuild_song_search()
            label = f"song search rebuild ({rows} songs)"
            print(f"\nimport {label:<38} {(time.perf_counter() - start) * 1000:8.0f}ms")
        if not artist_song_is_current():
            start = time.perf_counter()
            rows = rebuild_artist_song()
            label = f"artist song rebuild ({rows} rows)"
            print(f"\nimport {label:<38} {(time.perf_counter() - start) * 1000:8.0f}ms")


@pytest.fixture(scope="session")
def perf_database_template(django_db_setup, django_db_blocker):
    # Clone the imported baseline, including planner statistics and kit-owned tables that Django's serializer skips.
    template = f"test_perf_baseline_{uuid4().hex}"
    database = connection.settings_dict["NAME"]
    if connection.vendor != "postgresql" or not database.startswith("test_"):
        raise RuntimeError("Perf isolation requires a PostgreSQL test database")
    quote = connection.ops.quote_name
    with django_db_blocker.unblock():
        connection.close()
        with connection._nodb_cursor() as cursor:
            cursor.execute(f"CREATE DATABASE {quote(template)} TEMPLATE {quote(database)}")
    try:
        yield template
    finally:
        with django_db_blocker.unblock():
            connection.close()
            with connection._nodb_cursor() as cursor:
                # Preserve the seeded baseline for the next --reuse-db invocation.
                cursor.execute(f"DROP DATABASE {quote(database)}")
                cursor.execute(f"CREATE DATABASE {quote(database)} TEMPLATE {quote(template)}")
                cursor.execute(f"DROP DATABASE {quote(template)}")


@pytest.fixture(autouse=True)
def isolated_perf_database(perf_database_template, _django_db_helper, django_db_blocker):
    # TransactionTestCase flushes after each test. Restore before the next test without reimporting Gold or
    # wrapping requests in an atomic block: graph snapshots must own the outermost transaction.
    database = connection.settings_dict["NAME"]
    quote = connection.ops.quote_name
    with django_db_blocker.unblock():
        connection.close()
        with connection._nodb_cursor() as cursor:
            cursor.execute(f"DROP DATABASE {quote(database)}")
            cursor.execute(f"CREATE DATABASE {quote(database)} TEMPLATE {quote(perf_database_template)}")
        ContentType.objects.clear_cache()


# Machine-readable results for perf/compare.py: written when PERF_RESULTS names the output file.
_results: dict[str, dict] = {}


def _slo_assert_enabled() -> bool:
    # The A/B gate turns per-run asserts off and judges the SLO on the pooled median of every run instead.
    value = os.environ.get("PERF_SLO_ASSERT", "1")
    if value not in ("0", "1"):
        raise ValueError(f"PERF_SLO_ASSERT must be 0 or 1, got {value!r}")
    return value == "1"


@pytest.fixture(scope="session")
def perf_record():
    def record(scenario: str, timings_ms: list[float], *, slo_ms: float | None, queries: int | None = None) -> None:
        if scenario in _results:
            raise ValueError(f"perf scenario recorded twice: {scenario}")
        _results[scenario] = {"timings_ms": timings_ms, "slo_ms": slo_ms, "queries": queries}

    return record


def assert_within_slo(p50: float, slo_ms: float) -> None:
    if _slo_assert_enabled():
        assert p50 <= slo_ms


def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get("PERF_RESULTS")
    if path:
        Path(path).write_text(json.dumps({"version": 1, "scenarios": _results}, indent=2, sort_keys=True))
