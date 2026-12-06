import json
import os
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import psycopg
import pytest
from django.core.management import CommandError, call_command
from django.db import OperationalError, connection, transaction
from django.utils import timezone

from grow.bulk_import.BulkImportRun import GENRE_GRAPH_KIND, GENRE_TREES_KIND, BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt, ImportReceipt
from grow.bulk_import.lifecycle import accept_attempt, execute_merge, queue_attempt
from grow.bulk_import.merge_lock import IMPORT_LOCK_KEY
from grow.genre_graph.bulk_import.GenreGraphImportPayload import GenreGraphImportPayload
from grow.model.import_run.ImportRun import ImportRun
from grow.track.bulk_import.SongImportStaging import SongImportStaging
from grow.workload.consumer import WORKER_LOCK, consume_once, recover_dispatch, try_lock
from grow.workload.queue import request_maintenance
from grow.workload.WorkerJob import WorkerJob
from tests.utils.song_import_run import create_import_run, create_reviewed_song_run

pytestmark = [pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def durable_mode(settings):
    settings.GROW_BACKGROUND_BACKEND = "postgres"


def accepted_run():
    with transaction.atomic():
        run = create_reviewed_song_run(committed_on=timezone.now())
        attempt = accept_attempt(run)
    return run, attempt


def child_env():
    url = urlsplit(os.environ["POSTGRES_TEST_DATABASE_URL"])._replace(path="/" + connection.settings_dict["NAME"])
    return {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "tests.child_settings",
        "POSTGRES_TEST_DATABASE_URL": url.geturl(),
        "GROW_BACKGROUND_BACKEND": "postgres",
        "PYTHONPATH": str(Path.cwd()),
    }


def cycle():
    with try_lock(WORKER_LOCK, 0) as held:
        assert held
        return consume_once(lambda job: None)


@pytest.mark.parametrize("kill_at", ["dispatch", "merge", "receipt", "cleaned"])
def test_dead_worker_does_not_lose_or_reapply_accepted_import(kill_at):
    run, attempt = accepted_run()
    program = """
import os, signal, sys
import django
django.setup()
from django.conf import settings
settings.GROW_BACKGROUND_BACKEND = 'postgres'
from grow.bulk_import.lifecycle import execute_merge
from grow.model.import_run.ImportRun import ImportRun
from grow.track.bulk_import.SongImportStaging import SongImportStaging
from grow.workload import consumer

def die():
    os.kill(os.getpid(), signal.SIGKILL)

def merge():
    ImportRun.objects.create(kind='songs', count=1)
    if sys.argv[1] == 'merge':
        die()
    return {'imported': 1}

def handler(run_id, user_id, record, attempt_id):
    return execute_merge(run_id, attempt_id, SongImportStaging, merge, die if sys.argv[1] == 'receipt' else None)

consumer.import_handlers = lambda: {'songs': handler}
if sys.argv[1] == 'cleaned':
    consumer._settle = lambda *args: die()
with consumer.try_lock(consumer.WORKER_LOCK, 0) as held:
    if not held:
        sys.exit(2)
    consumer.consume_once(lambda job: die() if sys.argv[1] == 'dispatch' else None)
"""
    child = subprocess.run(
        [sys.executable, "-c", program, kill_at],
        capture_output=True,
        timeout=30,
        check=False,
        env=child_env(),
    )
    assert child.returncode == -signal.SIGKILL, child.stderr.decode()
    assert WorkerJob.objects.get(import_attempt=attempt).state == WorkerJob.State.DISPATCHED
    assert BulkImportRun.objects.filter(pk=run.pk).exists() == (kill_at != "cleaned")
    assert ImportReceipt.objects.filter(pk=run.pk).exists() == (kill_at in {"receipt", "cleaned"})

    def apply():
        assert kill_at not in {"receipt", "cleaned"}
        ImportRun.objects.create(kind=ImportRun.Kind.SONGS, count=1)
        return {"imported": 1}

    def handler(run_id, user_id, record, attempt_id):
        return execute_merge(run_id, attempt_id, SongImportStaging, apply)

    with patch("grow.workload.consumer.import_handlers", return_value={"songs": handler}):
        assert cycle()  # A cleaned receipt is settled before dispatching its staging purge.
    latest = ImportAttempt.objects.filter(run_id=run.pk).latest("attempt")
    assert latest.state == ImportAttempt.State.SUCCEEDED
    assert latest.data_applied
    assert latest.attempt == (1 if kill_at in {"dispatch", "cleaned"} else 2)
    assert ImportRun.objects.count() == 1
    assert ImportReceipt.objects.get(pk=run.pk).result == {"imported": 1}
    assert not BulkImportRun.objects.filter(pk=run.pk).exists()


@pytest.mark.parametrize("kind", [WorkerJob.Kind.STAGING_PURGE, WorkerJob.Kind.SONG_SEARCH, WorkerJob.Kind.ARTIST_SONG])
def test_maintenance_successor_survives_abandoned_dispatch(kind):
    job = WorkerJob.objects.create(kind=kind, state=WorkerJob.State.DISPATCHED, dispatch_count=1)
    request_maintenance(kind)
    request_maintenance(kind)
    assert cycle()
    job.refresh_from_db()
    assert job.reason == "worker_lost"
    successor = WorkerJob.objects.exclude(pk=job.pk).get()
    assert successor.state == WorkerJob.State.SUCCEEDED
    assert successor.dispatch_count == 2
    assert successor.queued_at == job.queued_at


@pytest.mark.parametrize(
    ("kind", "handler"),
    [
        (ImportRun.Kind.SONGS, "grow.track.bulk_import.merge.merge_song_import_run"),
        (ImportRun.Kind.ARTISTS, "grow.artist.bulk_import.merge.merge_artist_import_run"),
        (ImportRun.Kind.REGION_MAP, "grow.region_map.bulk_import.merge.merge_region_map_import_run"),
        (GENRE_TREES_KIND, "grow.genre_tree.bulk_import.merge.merge_genre_trees_import_run"),
        (GENRE_GRAPH_KIND, "grow.genre_graph.bulk_import.merge.merge_reference_graph_import_run"),
    ],
)
def test_registered_import_receives_only_persisted_metadata(kind, handler):
    with transaction.atomic():
        run = create_import_run(kind, user_id=456, record=True, committed_on=timezone.now())
        attempt = accept_attempt(run)

    def apply(*args, **kwargs):
        ImportReceipt.objects.create(run_id=run.pk, result={"imported": 1})

    with patch(handler, side_effect=apply) as execute:
        assert cycle()
    execute.assert_called_once_with(run.pk, 456, True, attempt_id=attempt.pk)
    assert WorkerJob.objects.get(import_attempt=attempt).state == WorkerJob.State.SUCCEEDED


def test_recovery_does_not_take_over_a_newer_dispatch():
    _, attempt = accepted_run()
    WorkerJob.objects.filter(import_attempt=attempt).update(state=WorkerJob.State.DISPATCHED, dispatch_count=1)
    stale = WorkerJob.objects.get(import_attempt=attempt)
    WorkerJob.objects.filter(pk=stale.pk).update(dispatch_count=2)
    with try_lock(WORKER_LOCK, 0) as held:
        assert held
        assert recover_dispatch(stale)
    job = WorkerJob.objects.get(import_attempt=attempt)
    assert job.state == WorkerJob.State.DISPATCHED
    assert job.dispatch_count == 2


def test_repeated_loss_before_claim_is_terminal_and_retains_staging():
    run, attempt = accepted_run()
    WorkerJob.objects.filter(import_attempt=attempt).update(state=WorkerJob.State.DISPATCHED, dispatch_count=3)
    assert not cycle()
    attempt.refresh_from_db()
    assert attempt.state == ImportAttempt.State.FAILED
    assert "staged data retained" in attempt.error
    assert BulkImportRun.objects.filter(pk=run.pk).exists()
    assert not ImportReceipt.objects.filter(pk=run.pk).exists()
    call_command("discard_failed_import", run.pk)
    assert BulkImportRun.objects.filter(pk=run.pk).exists()
    call_command("discard_failed_import", run.pk, apply=True)
    assert not BulkImportRun.objects.filter(pk=run.pk).exists()
    assert WorkerJob.objects.filter(kind=WorkerJob.Kind.STAGING_PURGE, state=WorkerJob.State.PENDING).exists()


@pytest.mark.parametrize("failure", ["sql", "database", "admission", "completion"])
def test_dispatch_distinguishes_terminal_failure_from_unknown_database_outcome(failure):
    run, attempt = accepted_run()

    def merge():
        if failure == "sql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT CAST('private input' AS integer)")
        if failure == "database":
            raise OperationalError("connection lost after sending query")
        return {"imported": 1}

    def handler(run_id, user_id, record, attempt_id):
        return execute_merge(run_id, attempt_id, SongImportStaging, merge)

    @contextmanager
    def admission():
        if failure == "admission":
            raise RuntimeError("no lease")
        yield
        if failure == "completion":
            raise RuntimeError("lost acknowledgement")

    with (
        patch("grow.workload.consumer.import_handlers", return_value={"songs": handler}),
        patch("grow.workload.consumer.production_activity", admission),
    ):
        if failure == "database":
            with pytest.raises(OperationalError, match="connection lost"):
                cycle()
        else:
            assert cycle()
    attempt.refresh_from_db()
    job = WorkerJob.objects.get(import_attempt=attempt)
    if failure == "database":
        assert job.state == WorkerJob.State.DISPATCHED
        assert attempt.state == ImportAttempt.State.RUNNING
        assert attempt.error is None
    else:
        assert (
            job.reason
            == {
                "sql": "execution_failed",
                "admission": "admission_refused",
                "completion": "admission_completion_failed",
            }[failure]
        )
        assert attempt.state == ImportAttempt.State.FAILED
        assert attempt.data_applied == (failure == "completion")
        assert "private input" not in attempt.error
        assert BulkImportRun.objects.filter(pk=run.pk).exists() == (failure != "completion")


def test_active_run_lock_defers_recovery_and_new_work():
    run, attempt = accepted_run()
    job = WorkerJob.objects.get(import_attempt=attempt)
    WorkerJob.objects.filter(pk=job.pk).update(state=WorkerJob.State.DISPATCHED, dispatch_count=1)
    _, queued = accepted_run()
    with psycopg.connect(child_env()["POSTGRES_TEST_DATABASE_URL"]) as other, other.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s, %s)", [IMPORT_LOCK_KEY, run.pk])
        assert not cycle()
        job.refresh_from_db()
        assert job.state == WorkerJob.State.DISPATCHED
        assert job.dispatch_count == 1
        assert WorkerJob.objects.get(import_attempt=queued).state == WorkerJob.State.PENDING


def test_legacy_adoption_is_atomic_idempotent_and_fences_old_messages(settings):
    old = BulkImportRun.objects.create(kind=GENRE_GRAPH_KIND, committed_on=timezone.now())
    staged = queue_attempt(old)
    clean = BulkImportRun.objects.create(kind=GENRE_GRAPH_KIND, committed_on=timezone.now())
    applied = queue_attempt(clean)
    ImportReceipt.objects.create(run_id=clean.pk, result={"imported": 1})
    missing = BulkImportRun.objects.create(kind=GENRE_GRAPH_KIND, committed_on=timezone.now())
    clean.delete()
    GenreGraphImportPayload.objects.create(run_id=old.pk, payload={})

    with pytest.raises(CommandError, match=str(missing.pk)):
        call_command("adopt_legacy_work", apply=True, legacy_stopped=True)
    assert not WorkerJob.objects.exists()
    applied.refresh_from_db()
    assert applied.state == ImportAttempt.State.QUEUED
    missing.delete()
    call_command("adopt_legacy_work")
    assert not WorkerJob.objects.exists()
    call_command("adopt_legacy_work", apply=True, legacy_stopped=True)
    call_command("adopt_legacy_work", apply=True, legacy_stopped=True)
    assert WorkerJob.objects.get(import_attempt=staged).reason == "adopted_legacy"
    assert WorkerJob.objects.exclude(kind=WorkerJob.Kind.IMPORT).count() == 3
    applied.refresh_from_db()
    assert applied.state == ImportAttempt.State.SUCCEEDED
    assert applied.result == {"imported": 1}
    settings.GROW_BACKGROUND_BACKEND = "legacy"
    with pytest.raises(ValueError, match="does not own its dispatch"):
        execute_merge(old.pk, staged.pk, GenreGraphImportPayload, lambda: pytest.fail("late legacy merge"))


def wait_for_status(status_file, process, predicate):
    deadline = time.monotonic() + 30
    while process.poll() is None and time.monotonic() < deadline:
        try:
            status = json.loads(status_file.read_text())
        except FileNotFoundError:
            pass
        else:
            if predicate(status):
                return status
        time.sleep(0.05)
    pytest.fail(f"Worker did not reach expected status, exit={process.poll()}")


def test_supervisor_replaces_killed_child_and_reaps_after_sigterm(tmp_path):
    run, attempt = accepted_run()
    status_file = tmp_path / "health.json"
    gate = tmp_path / "blocked"
    (tmp_path / "manage.py").write_text(
        """
import sys, time
from pathlib import Path
import django
django.setup()
from django.conf import settings
settings.GROW_BACKGROUND_BACKEND = 'postgres'
from django.core.management import execute_from_command_line
from grow.bulk_import.lifecycle import execute_merge
from grow.model.import_run.ImportRun import ImportRun
from grow.track.bulk_import.SongImportStaging import SongImportStaging
from grow.workload import consumer
from grow.management.commands import run_grow_worker

real_consume = consumer.consume_once

def consume(notify, **kwargs):
    def barrier(job):
        notify(job)
        if not Path("blocked").exists():
            Path("blocked").touch()
            while True:
                time.sleep(1)
    return real_consume(barrier, **kwargs)

def merge():
    ImportRun.objects.create(kind="songs", count=1)
    return {"imported": 1}

def handler(run_id, user_id, record, attempt_id):
    return execute_merge(run_id, attempt_id, SongImportStaging, merge)

run_grow_worker.consume_once = consume
consumer.import_handlers = lambda: {"songs": handler}
execute_from_command_line(sys.argv)
"""
    )
    env = {**child_env(), "GROW_WORKER_STATUS": str(status_file)}
    command = [sys.executable, str(Path("scripts/grow-worker.py").resolve())]

    def healthy():
        return subprocess.run([*command, "--health"], env=env, timeout=5, check=False).returncode == 0

    with subprocess.Popen(command, cwd=tmp_path, env=env) as supervisor:
        try:
            before = wait_for_status(
                status_file, supervisor, lambda status: status["phase"] == "dispatch" and gate.exists()
            )
            assert healthy()
            os.kill(before["pid"], signal.SIGKILL)
            wait_for_status(
                status_file, supervisor, lambda status: status["pid"] != before["pid"] and status["phase"] == "idle"
            )
            assert healthy()
            attempt.refresh_from_db()
            assert attempt.state == ImportAttempt.State.SUCCEEDED
            assert WorkerJob.objects.get(import_attempt=attempt).dispatch_count == 2
            assert ImportReceipt.objects.get(pk=run.pk).result == {"imported": 1}
            assert ImportRun.objects.count() == 1
        finally:
            supervisor.terminate()
            try:
                assert supervisor.wait(timeout=12) == 0
            except subprocess.TimeoutExpired:
                supervisor.kill()
                raise
    assert not healthy()
