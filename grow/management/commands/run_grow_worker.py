import json
import logging
import os
import signal
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from grow.bulk_import.merge_lock import CLIENT_CONNECTION_CHECK_INTERVAL
from grow.workload.consumer import WORKER_LOCK, consume_once, try_lock
from grow.workload.WorkerJob import WorkerJob

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Consume Grow's durable PostgreSQL background work; run under the worker supervisor."

    def add_arguments(self, parser):
        parser.add_argument("--status-file", required=True, type=Path)

    def handle(self, *args, status_file: Path, **options):
        if settings.GROW_BACKGROUND_BACKEND != "postgres" or connection.vendor != "postgresql":
            raise CommandError("The durable worker requires GROW_BACKGROUND_BACKEND=postgres and PostgreSQL")
        stopping = False

        def stop(signum, frame):
            nonlocal stopping
            stopping = True

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)

        def publish(phase: str, deadline: float, job_id: int | None = None):
            temporary = status_file.with_suffix(".next")
            temporary.write_text(
                json.dumps(
                    {"pid": os.getpid(), "parent": os.getppid(), "phase": phase, "deadline": deadline, "job": job_id}
                )
            )
            temporary.replace(status_file)

        def dispatched(job: WorkerJob):
            publish("dispatch", time.monotonic() + settings.Q_CLUSTER["timeout"], job.pk)
            logger.info("background_dispatch job=%s kind=%s dispatch=%s", job.pk, job.kind, job.dispatch_count)

        with try_lock(WORKER_LOCK, 0) as held:
            if not held:
                raise CommandError("Another durable worker owns the PostgreSQL execution slot")
            with connection.cursor() as cursor:
                cursor.execute(f"SET client_connection_check_interval = '{CLIENT_CONNECTION_CHECK_INTERVAL}'")
            next_sample = 0.0
            while not stopping:
                if time.monotonic() >= next_sample:
                    pending = WorkerJob.objects.filter(state=WorkerJob.State.PENDING)
                    oldest = pending.order_by("queued_at").values_list("queued_at", flat=True).first()
                    logger.info(
                        "background_queue pending=%s oldest_seconds=%s",
                        pending.count(),
                        int((timezone.now() - oldest).total_seconds()) if oldest else 0,
                    )
                    next_sample = time.monotonic() + 60
                worked = consume_once(dispatched, stopping=lambda: stopping)
                publish("idle", time.monotonic() + 90)
                if not worked and not stopping:
                    time.sleep(2)
