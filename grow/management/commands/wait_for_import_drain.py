import logging
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from grow.bulk_import.ImportAttempt import ImportAttempt, ImportReceipt
from grow.bulk_import.merge_lock import merge_is_live
from grow.workload.consumer import WORKER_LOCK, try_lock
from grow.workload.WorkerJob import WorkerJob

logger = logging.getLogger(__name__)

# The deploy runs this command with the new code against the previous schema, before migrations: load only
# columns that predate every migration, never the full row.
DRAIN_COLUMNS = ("run_id", "attempt", "state", "kind", "step", "started_at", "queued_at")

ACTIVE_STATES = (ImportAttempt.State.RUNNING, ImportAttempt.State.COMMITTING, ImportAttempt.State.CLEANING_UP)


def live_attempts() -> list[ImportAttempt]:
    """Active attempts whose worker still holds the run's advisory lock; a dead worker never blocks a deploy."""
    attempts = ImportAttempt.objects.only(*DRAIN_COLUMNS).filter(state__in=ACTIVE_STATES).order_by("run_id", "attempt")
    live = [attempt for attempt in attempts if merge_is_live(attempt.run_id)]
    # A queued finalization (receipt present) holds no lock yet but a restart would drop its queue entry.
    pending = (
        ImportAttempt.objects.only(*DRAIN_COLUMNS)
        .filter(state=ImportAttempt.State.QUEUED, run_id__in=ImportReceipt.objects.values("run_id"))
        .order_by("run_id", "attempt")
    )
    return live + list(pending)


def live_durable_jobs() -> list[int]:
    if settings.GROW_BACKGROUND_BACKEND != "postgres":
        return []
    with try_lock(WORKER_LOCK, 0) as free:
        if free:
            return []  # No durable consumer: a dispatched row alone is not proof of active work.
        return list(WorkerJob.objects.filter(state=WorkerJob.State.DISPATCHED).values_list("pk", flat=True))


class Command(BaseCommand):
    help = "Wait until no import merge is running, so a deploy does not kill one. Exits 1 on timeout."

    def add_arguments(self, parser):
        parser.add_argument("--timeout", type=int, required=True, help="Seconds to wait before failing")
        parser.add_argument("--interval", type=int, default=30, help="Seconds between checks")

    def handle(self, *args, timeout, interval, **options):
        deadline = time.monotonic() + timeout
        while True:
            active = live_attempts()
            jobs = live_durable_jobs()
            if not active and not jobs:
                self.stdout.write("No import running.")
                return
            now = timezone.now()
            summary = ", ".join(
                f"run={a.run_id} kind={a.kind} step={a.step} age={int((now - (a.started_at or a.queued_at)).total_seconds())}s"
                for a in active
            )
            if jobs:
                summary = f"{summary}; durable jobs={jobs}" if summary else f"durable jobs={jobs}"
            if time.monotonic() >= deadline:
                raise CommandError(f"imports still running after {timeout}s: {summary}")
            self.stdout.write(f"Waiting for imports: {summary}")
            time.sleep(min(interval, max(0, deadline - time.monotonic())))
