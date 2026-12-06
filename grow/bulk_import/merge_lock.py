import logging
from collections.abc import Iterator
from contextlib import contextmanager

from django.db import connection

from grow.bulk_import.BulkImportRun import BulkImportRun

logger = logging.getLogger(__name__)

IMPORT_LOCK_KEY = 0x696D7072  # pg advisory lock namespace, "impr"; the run id is the second key
CLIENT_CONNECTION_CHECK_INTERVAL = "10s"


@contextmanager
def hold_merge_lock(run_id: int) -> Iterator[None]:
    """
    Holds a session advisory lock on the run for the whole merge. A worker killed mid-merge
    (e.g. a redeploy) drops its connection and with it the lock, which is how `merge_was_lost` tells a dead merge
    from a running one.
    """
    if connection.vendor != "postgresql":  # the tests' in-memory SQLite has no advisory locks
        yield
        return
    with connection.cursor() as cursor:
        session = connection.connection
        # Postgres otherwise notices a killed worker only when it next writes to the socket, so a long statement keeps
        # running, and the lock stays held, after django-q killed the merge on its timeout.
        cursor.execute("SHOW client_connection_check_interval")
        (previous_interval,) = cursor.fetchone()
        cursor.execute(f"SET client_connection_check_interval = '{CLIENT_CONNECTION_CHECK_INTERVAL}'")
        cursor.execute("SELECT pg_advisory_lock(%s, %s)", [IMPORT_LOCK_KEY, run_id])
    try:
        yield
    finally:
        if connection.connection is session and connection.is_usable():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [IMPORT_LOCK_KEY, run_id])
                cursor.execute("SELECT set_config('client_connection_check_interval', %s, false)", [previous_interval])


def merge_is_live(run_id: int) -> bool:
    """True while a worker holds the run's session lock; the only proof of life (heartbeat age is never one)."""
    if connection.vendor != "postgresql":
        return False
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", [IMPORT_LOCK_KEY, run_id])
        (free,) = cursor.fetchone()
        if free:
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [IMPORT_LOCK_KEY, run_id])
    return not free


def claim_lost_merge(run_id: int, kind: str) -> BulkImportRun | None:
    """
    The run if its merge started, holds no lock (its worker died) and this caller won the right to enqueue it again,
    else None. Resets `started_on`, so concurrent pollers enqueue it once.
    """
    if connection.vendor != "postgresql":
        return None
    run = BulkImportRun.objects.filter(pk=run_id, kind=kind, started_on__isnull=False).first()
    if run is None:
        return None
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", [IMPORT_LOCK_KEY, run_id])
        (free,) = cursor.fetchone()
        if not free:
            return None
        try:
            if not BulkImportRun.objects.filter(pk=run_id, started_on=run.started_on).update(started_on=None):
                return None
        finally:
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", [IMPORT_LOCK_KEY, run_id])
    logger.warning("import run %s: merge lost to a worker restart, enqueueing it again", run_id)
    return run
