import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import DatabaseError, InterfaceError, connection, models, transaction
from django.utils import timezone

from grow.bulk_import.BulkImportDeletion import BulkImportDeletion
from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt, ImportReceipt
from grow.bulk_import.merge_lock import hold_merge_lock
from grow.bulk_import.progress import ProgressReporter, activate, committed, committing, deactivate, report_step
from grow.bulk_import.staging_partitions import (
    PARTITIONED_STAGING,
    analyze_run_partitions,
    delete_run_rows,
    purge_orphan_staging,
)
from grow.bulk_import.step_budget import StepBudgetExceeded, input_rows, step_budgets
from grow.workload.admission import admitted
from grow.workload.db_errors import known_sql_failure
from grow.workload.queue import check_import_dispatch, request_maintenance
from grow.workload.WorkerJob import WorkerJob

logger = logging.getLogger(__name__)


def queue_attempt(run: BulkImportRun) -> ImportAttempt:
    cutoff = timezone.now() - timedelta(days=30)
    (
        ImportAttempt.objects.filter(finished_at__lt=cutoff)
        .exclude(run_id__in=BulkImportRun.objects.values("pk"))
        .exclude(
            models.Q(kind__in=("songs", "artists"))
            & (
                models.Q(pipeline_run_request_id__isnull=False)
                | models.Q(data_applied=True)
                | models.Q(run_id__in=ImportReceipt.objects.values("pk"))
            )
        )
        .delete()
    )
    (
        ImportReceipt.objects.filter(applied_at__lt=cutoff)
        .exclude(run_id__in=BulkImportRun.objects.values("pk"))
        .exclude(run_id__in=ImportAttempt.objects.filter(kind__in=("songs", "artists")).values("run_id"))
        .delete()
    )
    number = (ImportAttempt.objects.filter(run_id=run.pk).aggregate(n=models.Max("attempt"))["n"] or 0) + 1
    return ImportAttempt.objects.create(
        run_id=run.pk,
        task_id=f"import-run-{run.pk}",
        kind=run.kind,
        mode=run.mode,
        user_id=run.user_id,
        attempt=number,
        pipeline_run_request_id=run.pipeline_run_request_id,
    )


def accept_attempt(run: BulkImportRun) -> ImportAttempt:
    if not connection.in_atomic_block:
        raise RuntimeError("An import must be accepted in the staging transaction")
    attempt = queue_attempt(run)
    if settings.GROW_BACKGROUND_BACKEND == "postgres":
        WorkerJob.objects.create(kind=WorkerJob.Kind.IMPORT, import_attempt=attempt, phase=WorkerJob.Phase.APPLY)
    return attempt


def _finalize(
    run_id: int,
    staging_models: tuple[type[models.Model], ...],
    invalidate: Callable[[], Any] | None,
    reporter: ProgressReporter,
) -> None:
    """Post-commit work, idempotent so a later attempt can redo it: cache invalidation, then staging cleanup."""
    try:
        if invalidate is not None:
            with report_step("invalidate_cache"):
                invalidate()
    finally:
        reporter.publish(state=ImportAttempt.State.CLEANING_UP)
        # The run goes first, in a short transaction: its staged rows are dropped after, so a worker killed in between
        # leaves only orphaned partitions, which the next purge drops, and never a run that blocks the next one.
        with report_step("cleanup"), transaction.atomic():
            delete_run_rows(staging_models, run_id)
            BulkImportDeletion.objects.filter(run_id=run_id).delete()
            BulkImportRun.objects.filter(pk=run_id).delete()
            if settings.GROW_BACKGROUND_BACKEND == "postgres" and any(
                model in PARTITIONED_STAGING for model in staging_models
            ):
                request_maintenance(WorkerJob.Kind.STAGING_PURGE)
        if settings.GROW_BACKGROUND_BACKEND == "legacy" and any(
            model in PARTITIONED_STAGING for model in staging_models
        ):
            with report_step("drop_staging") as timing:
                timing["rowcount"] = purge_orphan_staging()


@admitted
def execute_merge(
    run_id: int,
    attempt_id: int | None,
    staging_model: type[models.Model],
    merge: Callable[[], dict[str, Any]],
    invalidate: Callable[[], Any] | None = None,
    *,
    extra_staging_models: tuple[type[models.Model], ...] = (),
    public_errors: tuple[type[BaseException], ...] = (),
) -> dict[str, Any]:
    staging_models = (staging_model, *extra_staging_models)
    with hold_merge_lock(run_id):
        session = connection.connection
        durable = check_import_dispatch(run_id, attempt_id)
        # The receipt and the data commit together, even if the worker dies before publishing its result.
        receipt = ImportReceipt.objects.filter(pk=run_id).first()
        if receipt is not None:
            # Data already applied: a queued attempt only finalizes (invalidate + cleanup), it never merges again.
            attempt = ImportAttempt.objects.filter(pk=attempt_id, run_id=run_id).first() if attempt_id else None
            if attempt is None or attempt.state != ImportAttempt.State.QUEUED:
                return receipt.result
        else:
            run = BulkImportRun.objects.get(pk=run_id)
            attempt = (
                ImportAttempt.objects.get(pk=attempt_id, run_id=run_id)
                if attempt_id is not None
                else ImportAttempt.objects.filter(run_id=run_id).order_by("-attempt").first() or queue_attempt(run)
            )
        if attempt.state != ImportAttempt.State.QUEUED:
            raise ValueError(f"import run {run_id} attempt {attempt.attempt} is already {attempt.state}")
        latest = ImportAttempt.objects.filter(run_id=run_id).order_by("-attempt").first()
        if latest is None or latest.pk != attempt.pk:
            raise ValueError(f"import run {run_id} attempt {attempt.attempt} is superseded")
        # Atomic claim: reconcile may have failed this queued attempt (no worker) since the task was enqueued.
        claimed_at = timezone.now()
        rows = input_rows(run_id)
        if not ImportAttempt.objects.filter(pk=attempt.pk, state=ImportAttempt.State.QUEUED).update(
            state=ImportAttempt.State.RUNNING, started_at=claimed_at, worker_absent_since=None, input_rows=rows
        ):
            attempt.refresh_from_db(fields=["state"])
            raise ValueError(f"import run {run_id} attempt {attempt.attempt} is already {attempt.state}")
        BulkImportRun.objects.filter(pk=run_id).update(started_on=timezone.now())
        reporter = ProgressReporter(attempt)
        reporter.start()
        token = activate(reporter)
        applied = receipt is not None
        result = receipt.result if receipt is not None else None
        try:
            backend = {}
            if connection.vendor == "postgresql":
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pid, backend_start FROM pg_stat_activity WHERE pid = pg_backend_pid()")
                    pid, backend_start = cursor.fetchone()
                backend = {"backend_pid": pid, "backend_start": backend_start}
            if backend:
                reporter.watch_backend(pid, backend_start)
            reporter.publish(state=ImportAttempt.State.RUNNING, started_at=claimed_at, **backend)
            if receipt is not None:
                reporter.publish(data_applied=True, result=result)
            else:
                try:
                    with transaction.atomic():
                        if connection.vendor == "postgresql":
                            reporter.arm_budgets(step_budgets(attempt.kind, attempt.mode, rows), rows)
                        try:
                            if connection.vendor == "postgresql" and any(
                                model in PARTITIONED_STAGING for model in staging_models
                            ):
                                # A run's partitions are new tables with no statistics: plan on their real size.
                                with report_step("analyze_staging") as timing:
                                    timing["rowcount"] = analyze_run_partitions(run_id, staging_models)
                            result = merge()
                        finally:
                            reporter.disarm_budgets()
                        ImportReceipt.objects.create(run_id=run_id, result=result)
                        committing()
                except DatabaseError, InterfaceError:
                    if settings.GROW_BACKGROUND_BACKEND == "legacy":
                        _finalize(run_id, staging_models, None, reporter)
                    raise
                except BaseException as exc:
                    if not durable or isinstance(exc, Exception):
                        _finalize(run_id, staging_models, None, reporter)
                    raise
                applied = True
                committed()
                reporter.publish(data_applied=True, result=result)
            _finalize(run_id, staging_models, invalidate, reporter)
            if not durable:
                reporter.publish(
                    state=ImportAttempt.State.SUCCEEDED, result=result, data_applied=True, finished_at=timezone.now()
                )
            return result
        except BaseException as exc:
            if durable and (
                not isinstance(exc, Exception)
                or (isinstance(exc, (DatabaseError, InterfaceError)) and not known_sql_failure(exc, session))
            ):
                raise
            # Do not expose database exceptions (which can include SQL and input values) through the status endpoint.
            logger.exception("import run %s attempt %s failed (data_applied=%s)", run_id, attempt.attempt, applied)
            # `public_errors` are validation errors whose message holds no SQL nor input values, which the caller needs.
            if not applied and isinstance(exc, (*public_errors, StepBudgetExceeded)):
                error = f"{type(exc).__name__}: {exc}"
            else:
                error = f"{type(exc).__name__}: import {'post-commit processing' if applied else 'merge'} failed; see worker logs"
            reporter.publish(
                state=ImportAttempt.State.FAILED,
                data_applied=applied,
                result=result if applied else None,
                error=error,
                finished_at=timezone.now(),
            )
            reporter.close()
            if reporter.last_sample is not None:
                logger.warning(
                    "import run=%s attempt=%s last sql sample %s", run_id, attempt.attempt, reporter.last_sample
                )
            raise
        finally:
            deactivate(token)
            reporter.close()
