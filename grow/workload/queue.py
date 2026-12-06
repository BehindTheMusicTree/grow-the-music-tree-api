from contextvars import ContextVar

from django.db import connection, models

from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.bulk_import.ImportAttempt import ImportReceipt
from grow.workload.WorkerJob import WorkerJob

active_dispatch: ContextVar[tuple[int, int, object] | None] = ContextVar("grow_active_dispatch", default=None)


def without_durable_work(runs: models.QuerySet[BulkImportRun]) -> models.QuerySet[BulkImportRun]:
    return runs.exclude(pk__in=WorkerJob.objects.filter(import_attempt__isnull=False).values("import_attempt__run_id"))


def request_maintenance(kind: WorkerJob.Kind) -> None:
    if connection.vendor == "postgresql":
        WorkerJob.objects.get_or_create(kind=kind, state=WorkerJob.State.PENDING, import_attempt=None)


def check_import_dispatch(run_id: int, attempt_id: int | None) -> bool:
    jobs = WorkerJob.objects.filter(import_attempt__run_id=run_id)
    job = jobs.filter(import_attempt_id=attempt_id).first() if attempt_id is not None else None
    if job is None and not jobs.exists():
        return False
    dispatch = active_dispatch.get()
    if (
        job is None
        or job.state != WorkerJob.State.DISPATCHED
        or dispatch is None
        or dispatch[:2] != (job.pk, job.dispatch_count)
        or dispatch[2] is not connection.connection
    ):
        raise ValueError(f"import attempt {attempt_id} does not own its dispatch")
    if job.phase == WorkerJob.Phase.FINALIZE and not ImportReceipt.objects.filter(pk=run_id).exists():
        raise ValueError(f"finalization for attempt {attempt_id} has no commit receipt")
    return True
