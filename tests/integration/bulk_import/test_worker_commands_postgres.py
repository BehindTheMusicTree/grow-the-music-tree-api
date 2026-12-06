import signal
from datetime import timedelta
from unittest.mock import patch

import psycopg
import pytest
from django.core.management import CommandError, call_command
from django.db import transaction
from django.utils import timezone
from django_q.models import Task

from grow.bulk_import.BulkImportRun import GENRE_GRAPH_KIND, GENRE_TREES_KIND, BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt, ImportReceipt
from grow.bulk_import.lifecycle import accept_attempt, queue_attempt
from grow.management.commands import adopt_legacy_work, run_grow_worker
from grow.management.commands.wait_for_import_drain import live_durable_jobs
from grow.model.import_run.ImportRun import ImportRun
from grow.workload.consumer import WORKER_LOCK, import_handlers
from grow.workload.WorkerJob import WorkerJob
from tests.integration.bulk_import.test_worker_recovery_postgres import child_env
from tests.utils.song_import_run import create_import_run, create_reviewed_song_run

pytestmark = [pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def durable_mode(settings):
    settings.GROW_BACKGROUND_BACKEND = "postgres"


@pytest.fixture
def restored_signals():
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    yield
    for sig, handler in handlers.items():
        signal.signal(sig, handler)


def accepted_job():
    with transaction.atomic():
        run = create_reviewed_song_run(committed_on=timezone.now())
        accept_attempt(run)
    return WorkerJob.objects.get()


def test_worker_loop_publishes_status_samples_the_queue_and_stops_on_sigterm(tmp_path, restored_signals):
    job = accepted_job()
    status_file = tmp_path / "health.json"
    calls = []

    def consume(notify, stopping):
        calls.append(stopping())
        if len(calls) == 1:
            return False
        notify(job)
        signal.raise_signal(signal.SIGTERM)
        return True

    with patch.object(run_grow_worker, "consume_once", consume), patch.object(run_grow_worker.time, "sleep") as sleep:
        call_command("run_grow_worker", status_file=status_file)
    assert calls == [False, False]
    sleep.assert_called_once_with(2)
    assert '"phase": "idle"' in status_file.read_text()


def test_worker_refuses_the_legacy_backend(settings, tmp_path):
    settings.GROW_BACKGROUND_BACKEND = "legacy"
    with pytest.raises(CommandError, match="requires GROW_BACKGROUND_BACKEND=postgres"):
        call_command("run_grow_worker", status_file=tmp_path / "health.json")


def test_worker_refuses_a_second_execution_slot(tmp_path, restored_signals):
    with psycopg.connect(child_env()["POSTGRES_TEST_DATABASE_URL"]) as other, other.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s, %s)", [WORKER_LOCK, 0])
        with pytest.raises(CommandError, match="Another durable worker"):
            call_command("run_grow_worker", status_file=tmp_path / "health.json")


def test_live_durable_jobs_reports_dispatched_work_only_while_a_consumer_holds_the_slot():
    job = accepted_job()
    WorkerJob.objects.filter(pk=job.pk).update(state=WorkerJob.State.DISPATCHED)
    assert live_durable_jobs() == []
    with psycopg.connect(child_env()["POSTGRES_TEST_DATABASE_URL"]) as other, other.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s, %s)", [WORKER_LOCK, 0])
        assert live_durable_jobs() == [job.pk]


def test_wait_for_import_drain_times_out_on_a_live_durable_job():
    job = accepted_job()
    WorkerJob.objects.filter(pk=job.pk).update(state=WorkerJob.State.DISPATCHED)
    with psycopg.connect(child_env()["POSTGRES_TEST_DATABASE_URL"]) as other, other.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s, %s)", [WORKER_LOCK, 0])
        with pytest.raises(CommandError, match=f"durable jobs=\\[{job.pk}\\]"):
            call_command("wait_for_import_drain", timeout=0, interval=1)


def test_adoption_refuses_unconfirmed_or_legacy_apply(settings):
    with pytest.raises(CommandError, match="requires --legacy-stopped"):
        call_command("adopt_legacy_work", apply=True)
    settings.GROW_BACKGROUND_BACKEND = "legacy"
    with pytest.raises(CommandError, match="Apply requires"):
        call_command("adopt_legacy_work", apply=True, legacy_stopped=True)


def test_adoption_refuses_while_the_consumer_runs():
    with psycopg.connect(child_env()["POSTGRES_TEST_DATABASE_URL"]) as other, other.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s, %s)", [WORKER_LOCK, 0])
        with pytest.raises(CommandError, match="Stop the durable consumer"):
            call_command("adopt_legacy_work")


def test_staging_present_requires_each_kind_staging():
    present = adopt_legacy_work.staging_present
    assert not present(BulkImportRun(pk=1, kind=GENRE_GRAPH_KIND))
    assert not present(BulkImportRun(pk=1, kind=GENRE_TREES_KIND))
    assert not present(BulkImportRun(pk=1, kind=ImportRun.Kind.REGION_MAP))
    full = BulkImportRun.objects.create(kind=ImportRun.Kind.ARTISTS, mode=BulkImportRun.Mode.FULL)
    assert not present(full)
    delta = BulkImportRun.objects.create(kind=ImportRun.Kind.ARTISTS, mode=BulkImportRun.Mode.DELTA)
    assert not present(delta)
    manifest = BulkImportRun.objects.create(kind=ImportRun.Kind.ARTISTS, expected_parts={"artists": 1})
    assert not present(manifest)


def committed_run(kind=GENRE_GRAPH_KIND):
    run = create_import_run(kind, committed_on=timezone.now())
    return run, queue_attempt(run)


def record_task(attempt, *, success):
    handler = import_handlers()[attempt.kind]
    now = timezone.now()
    Task.objects.create(
        id=f"task-{attempt.pk}",
        name=f"task-{attempt.pk}",
        func=f"{handler.__module__}.{handler.__name__}",
        kwargs={"attempt_id": attempt.pk},
        group=attempt.task_id,
        started=now - timedelta(seconds=1),
        stopped=now,
        success=success,
    )


def test_adoption_classifies_terminal_and_recorded_outcomes():
    _, terminal = committed_run()
    ImportAttempt.objects.filter(pk=terminal.pk).update(state=ImportAttempt.State.FAILED)
    _, failed = committed_run()
    record_task(failed, success=False)
    call_command("adopt_legacy_work")
    call_command("adopt_legacy_work", apply=True, legacy_stopped=True)
    failed.refresh_from_db()
    assert failed.state == ImportAttempt.State.FAILED
    assert failed.error == "Legacy import failed; inspect worker logs"
    assert not WorkerJob.objects.filter(kind=WorkerJob.Kind.IMPORT).exists()


def test_adoption_leaves_ambiguous_history_unresolved():
    run, applied = committed_run()
    ImportAttempt.objects.filter(pk=applied.pk).update(state=ImportAttempt.State.SUCCEEDED)
    ImportReceipt.objects.create(run_id=run.pk, result={"imported": 1})
    done, succeeded = committed_run()
    record_task(succeeded, success=True)
    ImportReceipt.objects.filter(pk=done.pk).delete()
    with pytest.raises(CommandError, match="Unresolved committed runs"):
        call_command("adopt_legacy_work", apply=True, legacy_stopped=True)
    assert not WorkerJob.objects.filter(kind=WorkerJob.Kind.IMPORT).exists()


def test_adoption_interrupts_a_running_legacy_attempt_with_a_receipt():
    run, attempt = committed_run()
    ImportAttempt.objects.filter(pk=attempt.pk).update(state=ImportAttempt.State.RUNNING)
    ImportReceipt.objects.create(run_id=run.pk, result={"imported": 2})
    call_command("adopt_legacy_work", apply=True, legacy_stopped=True)
    attempt.refresh_from_db()
    assert attempt.state == ImportAttempt.State.INTERRUPTED
    assert attempt.data_applied
    job = WorkerJob.objects.get(kind=WorkerJob.Kind.IMPORT)
    assert job.phase == WorkerJob.Phase.FINALIZE
    assert job.reason == "adopted_legacy"
