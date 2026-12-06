import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from typing import Any

from django.db import DatabaseError, InterfaceError, connection, transaction
from django.db.models.functions import Coalesce
from django.utils import timezone

from grow.bulk_import.BulkImportRun import GENRE_GRAPH_KIND, GENRE_TREES_KIND, BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt, ImportReceipt
from grow.bulk_import.lifecycle import queue_attempt
from grow.bulk_import.merge_lock import IMPORT_LOCK_KEY
from grow.model.import_run.ImportRun import ImportRun
from grow.workload.admission import production_activity
from grow.workload.db_errors import known_sql_failure
from grow.workload.queue import active_dispatch
from grow.workload.WorkerJob import WorkerJob

logger = logging.getLogger(__name__)
WORKER_LOCK = 0x67726F77
MAX_DISPATCHES = 3
_leader: ContextVar[object | None] = ContextVar("grow_worker_leader", default=None)


def require_session(session: object | None) -> object:
    if session is None or connection.connection is not session or not connection.is_usable():
        raise RuntimeError("The background worker lost its leadership session")
    return session


@contextmanager
def try_lock(namespace: int, key: int) -> Iterator[bool]:
    with connection.cursor() as cursor:
        raw = connection.connection
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", [namespace, key])
        held = cursor.fetchone()[0]
    token = _leader.set(raw) if held and (namespace, key) == (WORKER_LOCK, 0) else None
    try:
        yield held
    finally:
        if token is not None:
            _leader.reset(token)
        if held and raw is connection.connection and connection.is_usable():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [namespace, key])


def import_handlers() -> dict[str, Callable[..., Any]]:
    from grow.artist.bulk_import.merge import merge_artist_import_run
    from grow.genre_graph.bulk_import.merge import merge_reference_graph_import_run
    from grow.genre_tree.bulk_import.merge import merge_genre_trees_import_run
    from grow.region_map.bulk_import.merge import merge_region_map_import_run
    from grow.track.bulk_import.merge import merge_song_import_run

    return {
        ImportRun.Kind.SONGS: merge_song_import_run,
        ImportRun.Kind.ARTISTS: merge_artist_import_run,
        ImportRun.Kind.REGION_MAP: merge_region_map_import_run,
        GENRE_TREES_KIND: merge_genre_trees_import_run,
        GENRE_GRAPH_KIND: merge_reference_graph_import_run,
    }


def _execute(job: WorkerJob) -> Any:
    from grow.artist_song.rebuild import rebuild_artist_song
    from grow.bulk_import.staging_partitions import purge_orphan_staging_task
    from grow.song_search.rebuild import rebuild_song_search

    if job.import_attempt_id is not None:
        attempt = job.import_attempt
        run = BulkImportRun.objects.get(pk=attempt.run_id, kind=attempt.kind, committed_on__isnull=False)
        handler = import_handlers()[run.kind]
        return handler(run.pk, run.user_id, run.record, attempt_id=attempt.pk)
    if job.kind == WorkerJob.Kind.SONG_SEARCH:
        return rebuild_song_search(only_if_not_ready=True)
    if job.kind == WorkerJob.Kind.ARTIST_SONG:
        return rebuild_artist_song(only_if_not_ready=True)
    if job.kind == WorkerJob.Kind.STAGING_PURGE:
        return purge_orphan_staging_task()
    raise ValueError(f"Unsupported background job kind: {job.kind}")


def _finish(job: WorkerJob, success: bool, reason: str) -> None:
    updated = WorkerJob.objects.filter(
        pk=job.pk, state=WorkerJob.State.DISPATCHED, dispatch_count=job.dispatch_count
    ).update(
        state=WorkerJob.State.SUCCEEDED if success else WorkerJob.State.FAILED,
        finished_at=timezone.now(),
        reason=reason,
    )
    if updated != 1:
        raise RuntimeError(f"Lost background job ownership: {job.pk}")


def _settle(job: WorkerJob, success: bool, reason: str) -> None:
    with transaction.atomic():
        _finish(job, success, reason)
        if job.import_attempt_id is None:
            return
        attempt = ImportAttempt.objects.select_for_update().get(pk=job.import_attempt_id)
        receipt = ImportReceipt.objects.filter(pk=attempt.run_id).first()
        if success and receipt is None:
            raise RuntimeError(f"Background import {job.pk} finished without a commit receipt")
        attempt.state = ImportAttempt.State.SUCCEEDED if success else ImportAttempt.State.FAILED
        attempt.finished_at = timezone.now()
        attempt.error = None if success else (attempt.error or _message(reason, receipt is not None))
        attempt.data_applied = receipt is not None
        attempt.result = receipt.result if receipt else None
        attempt.save(update_fields=["state", "finished_at", "error", "data_applied", "result"])


def _message(reason: str, applied: bool) -> str:
    if reason == "worker_loss_exhausted":
        if applied:
            return "Data committed; finalization exhausted; inspect cleanup before continuing"
        return "Import worker repeatedly stopped; staged data retained. Inspect worker logs before replacing this run."
    if reason == "admission_refused":
        return "Import worker could not obtain workload admission; inspect worker logs"
    if reason == "admission_completion_failed":
        return "Import worker could not confirm workload completion; inspect worker logs"
    if applied:
        return "Data committed; import post-commit processing failed; inspect worker logs"
    return "Import failed; inspect worker logs"


def recover_dispatch(job: WorkerJob) -> bool:
    session = _leader.get()
    require_session(session)
    dispatch = WorkerJob.objects.select_for_update().filter(
        pk=job.pk, state=WorkerJob.State.DISPATCHED, dispatch_count=job.dispatch_count
    )
    if job.import_attempt_id is None:
        with transaction.atomic():
            current = dispatch.first()
            if current is None:
                return True
            _finish(job, False, "worker_lost" if job.dispatch_count < MAX_DISPATCHES else "worker_loss_exhausted")
            if job.dispatch_count < MAX_DISPATCHES:
                pending, _ = WorkerJob.objects.get_or_create(kind=job.kind, state=WorkerJob.State.PENDING)
                WorkerJob.objects.filter(pk=pending.pk).update(
                    queued_at=job.queued_at,
                    original_job_id=job.original_job_id or job.pk,
                    dispatch_count=job.dispatch_count,
                )
        return True
    run_id = job.import_attempt.run_id
    with try_lock(IMPORT_LOCK_KEY, run_id) as held:
        if not held:
            return False
        require_session(session)
        with transaction.atomic():
            current = dispatch.first()
            if current is None:
                return True
            attempt = ImportAttempt.objects.select_for_update().get(pk=job.import_attempt_id)
            latest = ImportAttempt.objects.filter(run_id=run_id).order_by("-attempt").first()
            if latest is None or latest.pk != attempt.pk:
                _finish(job, False, "superseded")
                return True
            receipt = ImportReceipt.objects.filter(pk=run_id).first()
            run = BulkImportRun.objects.filter(pk=run_id).first()
            if attempt.state in {ImportAttempt.State.SUCCEEDED, ImportAttempt.State.FAILED}:
                _finish(job, attempt.state == ImportAttempt.State.SUCCEEDED, "recovered_outcome")
                return True
            if receipt and run is None:
                _finish(job, True, "recovered_cleaned_receipt")
                ImportAttempt.objects.filter(pk=attempt.pk).update(
                    state=ImportAttempt.State.SUCCEEDED,
                    data_applied=True,
                    result=receipt.result,
                    error=None,
                    finished_at=timezone.now(),
                )
                return True
            phase = WorkerJob.Phase.FINALIZE if receipt else WorkerJob.Phase.APPLY
            count = job.dispatch_count if phase == job.phase else 0
            exhausted = count >= MAX_DISPATCHES or run is None
            logger.warning(
                "dispatch_reclaimed job=%s run=%s attempt=%s phase=%s exhausted=%s",
                job.pk,
                run_id,
                attempt.pk,
                phase,
                exhausted,
            )
            if not exhausted and phase == job.phase and attempt.state == ImportAttempt.State.QUEUED:
                WorkerJob.objects.filter(pk=job.pk).update(
                    state=WorkerJob.State.PENDING, phase=phase, dispatch_count=count, reason="worker_lost"
                )
                return True
            _finish(job, False, "worker_loss_exhausted" if exhausted else "worker_lost")
            ImportAttempt.objects.filter(pk=attempt.pk).update(
                state=ImportAttempt.State.FAILED if exhausted else ImportAttempt.State.INTERRUPTED,
                data_applied=receipt is not None,
                result=receipt.result if receipt else None,
                finished_at=timezone.now(),
                error=_message("worker_loss_exhausted", receipt is not None)
                if exhausted
                else "Worker stopped; retry queued",
            )
            if run is not None and not exhausted:
                BulkImportRun.objects.filter(pk=run_id).update(started_on=None)
                WorkerJob.objects.create(
                    kind=WorkerJob.Kind.IMPORT,
                    import_attempt=queue_attempt(run),
                    phase=phase,
                    queued_at=job.queued_at,
                    original_job_id=job.original_job_id or job.pk,
                    dispatch_count=count,
                )
    return True


def consume_once(notify: Callable[[WorkerJob], None], *, stopping: Callable[[], bool] = lambda: False) -> bool:
    session = require_session(_leader.get())
    for stranded in WorkerJob.objects.filter(state=WorkerJob.State.DISPATCHED).order_by("pk"):
        if stopping() or not recover_dispatch(stranded):
            return False
    job = (
        WorkerJob.objects.filter(state=WorkerJob.State.PENDING)
        .order_by("queued_at", Coalesce("original_job_id", "pk"), "pk")
        .first()
    )
    if job is None or stopping():
        return False
    lock = try_lock(IMPORT_LOCK_KEY, job.import_attempt.run_id) if job.import_attempt_id else nullcontext(True)
    with lock as held:
        if not held or stopping():
            return False
        require_session(session)
        with transaction.atomic():
            job = WorkerJob.objects.select_for_update().get(pk=job.pk, state=WorkerJob.State.PENDING)
            job.state = WorkerJob.State.DISPATCHED
            job.dispatch_count += 1
            job.dispatched_at = timezone.now()
            job.save(update_fields=["state", "dispatch_count", "dispatched_at"])
        notify(job)
        require_session(session)
        _run_dispatch(job, session)
    return True


def _run_dispatch(job: WorkerJob, session: object) -> None:
    entered = completed = False
    reason = "completed"
    token = active_dispatch.set((job.pk, job.dispatch_count, session))
    try:
        try:
            with production_activity():
                entered = True
                require_session(session)
                _execute(job)
                completed = True
        except Exception as exc:
            if isinstance(exc, (DatabaseError, InterfaceError)) and not known_sql_failure(exc, session):
                # A fresh worker checks the commit receipt before doing anything with this dispatch.
                raise
            reason = (
                "admission_completion_failed" if completed else "execution_failed" if entered else "admission_refused"
            )
            logger.exception("background_dispatch_failed job=%s kind=%s reason=%s", job.pk, job.kind, reason)
    finally:
        active_dispatch.reset(token)
    require_session(session)
    _settle(job, reason == "completed", reason)
