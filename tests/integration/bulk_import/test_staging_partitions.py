import threading
from unittest.mock import patch

import psycopg
import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from grow.bulk_import import lifecycle, staging_partitions
from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt
from grow.bulk_import.lifecycle import execute_merge, queue_attempt
from grow.bulk_import.staging_partitions import (
    PARTITIONED_STAGING,
    ensure_partition,
    partition_name,
    purge_orphan_staging,
)
from grow.model.import_run.ImportRun import ImportRun
from grow.track.bulk_import.SongAssignmentStaging import SongAssignmentStaging
from grow.track.bulk_import.SongImportStaging import SongImportStaging
from tests.utils.AppApiClient import AppApiClient
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_song_graph

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

STAGING_TABLES = [model._meta.db_table for model in PARTITIONED_STAGING]
RUNS = reverse("song-list") + "songs/import-runs/"


@pytest.fixture(autouse=True)
def no_leftover_partitions():
    # The flush between transactional tests truncates staging but keeps the partitions other tests created.
    purge_orphan_staging()


def relation(name):
    with connection.cursor() as cursor:
        cursor.execute("SELECT relkind, relpersistence, relispartition FROM pg_class WHERE relname = %s", [name])
        return cursor.fetchone()


def stage_songs(run_id, count):
    ensure_partition(SongImportStaging, run_id)
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO grow_song_import_staging (run_id, part, musicbrainz_recording_id, title, artist) "
            "SELECT %s, n %% 10, gen_random_uuid(), 'title ' || n, 'artist' FROM generate_series(1, %s) n",
            [run_id, count],
        )


def staging_deletes(queries):
    return [q["sql"] for q in queries if q["sql"].lstrip().upper().startswith("DELETE") and "_staging" in q["sql"]]


def test_large_staging_tables_are_partitioned_and_each_run_gets_an_unlogged_partition():
    assert [relation(table)[0] for table in STAGING_TABLES] == ["p", "p", "p"]
    ensure_partition(SongImportStaging, 7)
    ensure_partition(SongImportStaging, 7)  # idempotent
    ensure_partition(SongImportStaging, 8)
    assert relation(partition_name(SongImportStaging, 7)) == ("r", "u", True)
    assert relation(partition_name(SongImportStaging, 8)) == ("r", "u", True)
    assert relation(partition_name(SongAssignmentStaging, 7)) is None


def test_rolled_back_upload_leaves_no_partition():
    def upload():
        with transaction.atomic():
            ensure_partition(SongImportStaging, 9)
            raise RuntimeError

    with pytest.raises(RuntimeError):
        upload()
    assert relation(partition_name(SongImportStaging, 9)) is None


def test_finalize_drops_the_run_partitions_without_deleting_rows():
    run = BulkImportRun.objects.create(kind=ImportRun.Kind.SONGS, committed_on=timezone.now())
    stage_songs(run.pk, 200_000)
    attempt = queue_attempt(run)

    with CaptureQueriesContext(connection) as queries:
        execute_merge(run.pk, attempt.pk, SongImportStaging, lambda: {"imported": 0})

    assert not staging_deletes(queries)
    assert not BulkImportRun.objects.filter(pk=run.pk).exists()
    assert relation(partition_name(SongImportStaging, run.pk)) is None
    attempt.refresh_from_db()
    steps = {step["label"]: step for step in attempt.completed_steps}
    assert steps["analyze_staging"]["rowcount"] == 1
    assert steps["drop_staging"]["rowcount"] == 1
    assert attempt.state == ImportAttempt.State.SUCCEEDED


def test_worker_killed_before_the_drop_leaves_an_orphan_the_next_purge_drops():
    run = BulkImportRun.objects.create(kind=ImportRun.Kind.SONGS, committed_on=timezone.now())
    stage_songs(run.pk, 10)
    attempt = queue_attempt(run)

    with (
        patch.object(lifecycle, "purge_orphan_staging", side_effect=SystemExit("killed")),
        pytest.raises(SystemExit),
    ):
        execute_merge(run.pk, attempt.pk, SongImportStaging, lambda: {"imported": 0})

    assert not BulkImportRun.objects.filter(pk=run.pk).exists()
    assert relation(partition_name(SongImportStaging, run.pk)) is not None
    assert purge_orphan_staging() == 1
    assert relation(partition_name(SongImportStaging, run.pk)) is None


def test_purge_keeps_live_runs_and_skips_a_locked_orphan_until_released(monkeypatch):
    monkeypatch.setattr(staging_partitions, "DROP_LOCK_TIMEOUT", "100ms")
    live = BulkImportRun.objects.create(kind=ImportRun.Kind.SONGS)
    stage_songs(live.pk, 1)
    stage_songs(live.pk + 1000, 1)  # no run: an orphan
    orphan = partition_name(SongImportStaging, live.pk + 1000)

    settings = connection.settings_dict
    holder = psycopg.connect(
        dbname=settings["NAME"],
        user=settings["USER"],
        password=settings["PASSWORD"],
        host=settings["HOST"],
        port=settings["PORT"],
    )
    try:
        holder.execute(f"SELECT count(*) FROM {orphan}")  # holds ACCESS SHARE until rollback
        assert purge_orphan_staging() == 0
        assert relation(orphan) is not None
        holder.rollback()
        assert purge_orphan_staging() == 1
    finally:
        holder.close()
    assert relation(orphan) is None
    assert relation(partition_name(SongImportStaging, live.pk)) is not None


def test_create_run_abandons_a_large_run_without_deleting_its_rows():
    api = AppApiClient()
    dataset = install_song_graph({ModelFixtureFactory(None).create_genre("Rock"): []})
    dataset.refresh_from_db()
    body = {
        "mode": "full",
        "graph_revision": str(dataset.revision),
        "membership_revision": str(dataset.membership_revision),
        "expected_parts": {"songs": 1, "assignments": 1},
    }
    abandoned = BulkImportRun.objects.create(kind=ImportRun.Kind.SONGS)
    stage_songs(abandoned.pk, 50_000)

    with (
        patch("grow.view.viewset.mixin.BulkImportRunMixin.enqueue_purge") as enqueue,
        CaptureQueriesContext(connection) as queries,
    ):
        response = api.post(RUNS, body, format="json")

    assert response.status_code == 201, response.content
    assert not staging_deletes(queries)
    enqueue.assert_called_once_with()
    assert not BulkImportRun.objects.filter(pk=abandoned.pk).exists()
    assert purge_orphan_staging() == 1
    assert relation(partition_name(SongImportStaging, abandoned.pk)) is None
    upload = api.put(
        f"{RUNS}{abandoned.pk}/parts/0/",
        b"",
        format=None,
        content_type="application/x-ndjson",
        HTTP_CONTENT_ENCODING="gzip",
    )
    assert upload.status_code == 404


def test_concurrent_partition_creation_for_two_runs():
    runs = [BulkImportRun.objects.create(kind=ImportRun.Kind.SONGS) for _ in range(2)]
    errors = []

    def create(run_id):
        try:
            with transaction.atomic():
                ensure_partition(SongImportStaging, run_id)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=create, args=(run.pk,)) for run in runs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert all(relation(partition_name(SongImportStaging, run.pk)) for run in runs)
