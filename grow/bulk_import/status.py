import logging
from datetime import timedelta
from typing import Any

from django.db import DatabaseError, connection, transaction
from django.utils import timezone
from django_q.models import Task
from django_q.status import Stat

from grow.bulk_import.BulkImportRun import GENRE_GRAPH_KIND, BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt, ImportReceipt
from grow.bulk_import.lifecycle import queue_attempt
from grow.bulk_import.merge_lock import IMPORT_LOCK_KEY
from grow.bulk_import.progress import TERMINAL_STATES
from grow.genre_graph.bulk_import.GenreGraphImportPayload import GenreGraphImportPayload

logger = logging.getLogger(__name__)


def sql_activity(attempt: ImportAttempt) -> dict[str, Any]:
    if connection.vendor != "postgresql" or attempt.backend_pid is None:
        return {"availability": "unavailable"}
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT state, EXTRACT(EPOCH FROM (clock_timestamp() - query_start)), wait_event_type,"
                " cardinality(pg_blocking_pids(pid)) FROM pg_stat_activity WHERE pid = %s AND backend_start = %s",
                [attempt.backend_pid, attempt.backend_start],
            )
            row = cursor.fetchone()
        if row is None:
            return {"availability": "available", "session_present": False}
        state, age, wait, blockers = row
        if state is None:
            return {"availability": "unavailable"}
        return {
            "availability": "available",
            "session_present": True,
            "state": state,
            "query_age_seconds": max(0, float(age)) if age is not None else None,
            "wait_event_type": wait,
            "blocker_count": blockers,
        }
    except DatabaseError:
        logger.warning("import run %s SQL diagnostic unavailable", attempt.run_id, exc_info=True)
        return {"availability": "unavailable"}


def progress_payload(attempt: ImportAttempt):
    fields = (
        "run_id",
        "task_id",
        "kind",
        "mode",
        "attempt",
        "state",
        "queued_at",
        "started_at",
        "finished_at",
        "step",
        "step_started_at",
        "last_progress_at",
        "heartbeat_at",
        "completed_steps",
        "data_applied",
        "worker_absent_since",
    )
    payload = {field: getattr(attempt, field) for field in fields}
    payload["sql"] = sql_activity(attempt) if attempt.state not in TERMINAL_STATES else {"availability": "unavailable"}
    payload["observability_stale"] = attempt.state not in (*TERMINAL_STATES, "queued") and (
        attempt.heartbeat_at is None or (timezone.now() - attempt.heartbeat_at).total_seconds() >= 90
    )
    return payload


MAX_ATTEMPTS = 3
WORKER_STOPPED_AFTER_COMMIT = "Worker stopped after data commit; finalizing"


def _can_resume_finalization(attempt: ImportAttempt) -> bool:
    """A terminal attempt whose worker vanished after the data commit, with the run still to clean up."""
    return (
        attempt.state in (ImportAttempt.State.FAILED, ImportAttempt.State.INTERRUPTED)
        and (attempt.error or "").startswith("Worker stopped after data commit")
        and ImportReceipt.objects.filter(pk=attempt.run_id).exists()
        and BulkImportRun.objects.filter(pk=attempt.run_id).exists()
        and not ImportAttempt.objects.filter(run_id=attempt.run_id, attempt__gt=attempt.attempt).exists()
        and attempt.attempt < MAX_ATTEMPTS
    )


# A redeploy restarts the worker within about a minute; this long without one, nothing will pick the attempt up.
WORKER_ABSENT_GRACE_SECONDS = 600


def _abandon_if_no_worker(attempt: ImportAttempt) -> bool:
    """
    Fails a queued attempt once no django-q cluster has been alive for WORKER_ABSENT_GRACE_SECONDS, else it would stay
    queued forever. True if it did. Not retried: the operator restarts the run once a worker is back, and the atomic
    claim in `execute_merge` stops a late worker from merging it anyway.
    """
    if ImportReceipt.objects.filter(pk=attempt.run_id).exists():
        return False  # data is committed: a finalize-only attempt must wait for a worker, failing it would skip cleanup
    task = Task.objects.filter(group=attempt.task_id).order_by("-stopped").first()
    if task is not None and (task.kwargs or {}).get("attempt_id") == attempt.pk:
        return False  # the worker already ran it; the lock path below records its outcome
    now = timezone.now()
    queued = ImportAttempt.objects.filter(pk=attempt.pk, state=ImportAttempt.State.QUEUED)
    # Cluster stat keys expire 3 s after the cluster's last guard cycle, so an empty list means no cluster runs.
    try:
        worker_alive = bool(Stat.get_all())
    except Exception:  # Redis unreachable: unknown, not absent; the status read must not fail nor abandon on it
        logger.warning("could not read django-q cluster stats", exc_info=True)
        return False
    if worker_alive:
        queued.filter(worker_absent_since__isnull=False).update(worker_absent_since=None)
        return False
    queued.filter(worker_absent_since__isnull=True).update(worker_absent_since=now)
    with transaction.atomic():
        abandoned = queued.filter(worker_absent_since__lte=now - timedelta(seconds=WORKER_ABSENT_GRACE_SECONDS)).update(
            state=ImportAttempt.State.FAILED,
            finished_at=now,
            error=f"No import worker running for {WORKER_ABSENT_GRACE_SECONDS} s; the queued import was abandoned",
        )
        if abandoned and attempt.kind == GENRE_GRAPH_KIND:
            # Like a failed graph merge, release the single-run slot: a new graph import answers 409 while a run exists.
            GenreGraphImportPayload.objects.filter(run_id=attempt.run_id).delete()
            BulkImportRun.objects.filter(pk=attempt.run_id).delete()
    return bool(abandoned)


def reconcile(attempt: ImportAttempt) -> ImportAttempt | None:
    """Only disappearance of the session lock permits recovery; heartbeat age is never evidence of death."""
    if attempt.state == ImportAttempt.State.QUEUED and _abandon_if_no_worker(attempt):
        return None
    resume = False
    if attempt.state in TERMINAL_STATES:
        receipt = ImportReceipt.objects.filter(pk=attempt.run_id).first()
        resume = _can_resume_finalization(attempt)
        if receipt is not None and not attempt.data_applied:
            fields = {"data_applied": True, "result": receipt.result}
            if not resume:
                fields["error"] = "Data committed; inspect worker logs and cleanup before continuing"
            ImportAttempt.objects.filter(pk=attempt.pk).update(**fields)
        if not resume:
            return None
    if connection.vendor != "postgresql":
        return None
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", [IMPORT_LOCK_KEY, attempt.run_id])
        if not cursor.fetchone()[0]:
            return None
    try:
        with transaction.atomic():
            current = ImportAttempt.objects.select_for_update().get(pk=attempt.pk)
            if resume:
                if not _can_resume_finalization(current):
                    return None
            elif current.state in TERMINAL_STATES:
                return None
            receipt = ImportReceipt.objects.filter(pk=attempt.run_id).first()
            run = BulkImportRun.objects.filter(pk=attempt.run_id).first()
            task = Task.objects.filter(group=attempt.task_id).order_by("-stopped").first()
            if task is not None and (task.kwargs or {}).get("attempt_id") != attempt.pk:
                task = None
            if current.state == "queued" and task is None and (run is None or run.started_on is None):
                return None
            finalize = False
            if receipt is not None:
                current.data_applied = True
                current.result = receipt.result
                if (task is not None and task.success) or (task is None and run is None):
                    current.state = ImportAttempt.State.SUCCEEDED
                    current.error = None
                elif task is None and attempt.attempt < MAX_ATTEMPTS:
                    current.state = ImportAttempt.State.INTERRUPTED
                    current.error = WORKER_STOPPED_AFTER_COMMIT
                    finalize = True
                else:
                    current.state = ImportAttempt.State.FAILED
                    current.error = (
                        "Worker stopped after data commit; finalization gave up after "
                        f"{MAX_ATTEMPTS} attempts, inspect cleanup before continuing"
                        if task is None
                        else "Import failed after data commit; see worker logs"
                    )
            elif task is not None:
                current.state = ImportAttempt.State.SUCCEEDED if task.success else ImportAttempt.State.FAILED
                current.result = task.result if task.success else None
                current.error = None if task.success else "Import failed; see worker logs"
            else:
                current.state = ImportAttempt.State.INTERRUPTED
                current.error = "Worker session ended before a durable result was recorded"
            current.finished_at = timezone.now()
            current.save()
            if (
                receipt is None
                and current.sql_samples
                and current.state
                in (
                    ImportAttempt.State.FAILED,
                    ImportAttempt.State.INTERRUPTED,
                )
            ):
                logger.warning(
                    "import run=%s attempt=%s last sql sample %s",
                    current.run_id,
                    current.attempt,
                    current.sql_samples[-1],
                )
            if run is not None and task is None and (receipt is None or finalize):
                BulkImportRun.objects.filter(pk=run.pk).update(started_on=None)
                return queue_attempt(run)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [IMPORT_LOCK_KEY, attempt.run_id])
    return None
