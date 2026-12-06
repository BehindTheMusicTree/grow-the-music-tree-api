"""
Per-run partitions of the large staging tables.

A full songs run stages about 30M rows per table. Deleting them with one `DELETE` takes minutes, bloats the table and,
in a request, exceeds the web `statement_timeout`. On PostgreSQL each run therefore stages into its own UNLOGGED
partition `<table>_r<run_id>` of a table partitioned by `run_id`, and cleanup drops the partition, in milliseconds
whatever its size. SQLite (unit tests) keeps plain tables and deletes rows.

A partition outlives its `BulkImportRun` only when a worker died between deleting the run and dropping the partition,
or when `create_import_run` abandoned the run. Run ids are never reused, so a partition whose run is gone is an
orphan that `purge_orphan_staging` drops, on every cleanup and on every abandonment.
"""

import logging
import re

from django.conf import settings
from django.db import OperationalError, connection, models, transaction
from django.db.models import Model
from psycopg.errors import LockNotAvailable

from grow.artist.bulk_import.ArtistImportStaging import ArtistImportStaging
from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.track.bulk_import.SongAssignmentStaging import SongAssignmentStaging
from grow.track.bulk_import.SongImportStaging import SongImportStaging

logger = logging.getLogger(__name__)

PARTITIONED_STAGING: tuple[type[Model], ...] = (SongImportStaging, SongAssignmentStaging, ArtistImportStaging)

# A drop waits for every statement using the parent table (an upload's COPY, a merge reading it). It gives up after
# this long and leaves the orphan to the next purge, so a purge never blocks the worker behind a long upload.
DROP_LOCK_TIMEOUT = "5s"


def is_partitioned(model: type[Model]) -> bool:
    return connection.vendor == "postgresql" and model in PARTITIONED_STAGING


def partition_name(model: type[Model], run_id: int) -> str:
    return f"{model._meta.db_table}_r{int(run_id)}"


def ensure_partition(model: type[Model], run_id: int) -> None:
    """
    Creates and attaches `run_id`'s partition of `model`'s table unless it exists. A no-op for other models and on SQLite.
    CREATE TABLE ... PARTITION OF locks the parent ACCESS EXCLUSIVE, which would wait behind a merge reading it for
    hours: ATTACH only takes SHARE UPDATE EXCLUSIVE. Runs inside the caller's transaction, so a rolled-back upload
    leaves no partition.
    """
    if not is_partitioned(model):
        return
    name = partition_name(model, run_id)
    quote = connection.ops.quote_name
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s) IS NOT NULL", [name])
        if cursor.fetchone()[0]:
            return
        cursor.execute(f"CREATE UNLOGGED TABLE {quote(name)} (LIKE {quote(model._meta.db_table)} INCLUDING DEFAULTS)")
        cursor.execute(
            f"ALTER TABLE {quote(model._meta.db_table)} ATTACH PARTITION {quote(name)} FOR VALUES IN ({int(run_id)})"
        )


def run_partitions(run_id: int, models_: tuple[type[Model], ...] = PARTITIONED_STAGING) -> list[str]:
    """The names of `run_id`'s existing partitions (PostgreSQL only)."""
    if connection.vendor != "postgresql":
        return []
    names = [partition_name(model, run_id) for model in models_ if is_partitioned(model)]
    if not names:
        return []
    with connection.cursor() as cursor:
        cursor.execute("SELECT relname FROM pg_class WHERE relname = ANY(%s) AND relispartition ORDER BY 1", [names])
        return [row[0] for row in cursor.fetchall()]


def analyze_run_partitions(run_id: int, models_: tuple[type[Model], ...]) -> int:
    """
    ANALYZEs the partitions of `run_id` that `models_` stage into, and returns how many. A partition is created for
    the run, so it has no statistics: the merge would plan on a guessed row count. Part of the merge's transaction.
    """
    names = run_partitions(run_id, tuple(model for model in models_ if model in PARTITIONED_STAGING))
    with connection.cursor() as cursor:
        for name in names:
            cursor.execute(f"ANALYZE {connection.ops.quote_name(name)}")
    return len(names)


def _orphan_partitions() -> list[tuple[str, int]]:
    patterns = {
        model._meta.db_table: re.compile(rf"^{re.escape(model._meta.db_table)}_r(\d+)$")
        for model in PARTITIONED_STAGING
    }
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT p.relname, c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "JOIN pg_class p ON p.oid = i.inhparent "
            "WHERE p.relname = ANY(%s) AND p.relnamespace = current_schema()::regnamespace ORDER BY 2",
            [list(patterns)],
        )
        found = [
            (child, int(match.group(1)))
            for parent, child in cursor.fetchall()
            if (match := patterns[parent].match(child))
        ]
    alive = set(BulkImportRun.objects.filter(pk__in={run_id for _, run_id in found}).values_list("pk", flat=True))
    return [(name, run_id) for name, run_id in found if run_id not in alive]


def purge_orphan_staging() -> int:
    """
    Removes the staged rows of the runs that no longer exist and returns how many partitions (PostgreSQL) or rows
    (SQLite) it removed. Idempotent and resumable: a killed purge leaves the rest for the next one. A partition whose
    drop waits too long for a lock is skipped and logged.
    """
    if connection.vendor != "postgresql":
        alive = BulkImportRun.objects.values("pk")
        return sum(model._default_manager.exclude(run_id__in=alive).delete()[0] for model in PARTITIONED_STAGING)
    dropped = 0
    quote = connection.ops.quote_name
    for name, run_id in _orphan_partitions():
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SELECT set_config('lock_timeout', %s, true)", [DROP_LOCK_TIMEOUT])
                cursor.execute(f"DROP TABLE IF EXISTS {quote(name)}")
        except OperationalError as exc:
            if not isinstance(exc.__cause__, LockNotAvailable):
                raise
            logger.warning("staging partition %s of run %s is locked; its drop is left to the next purge", name, run_id)
            continue
        dropped += 1
    return dropped


def purge_orphan_staging_task() -> int:
    """The django-q entry point of `purge_orphan_staging`."""
    removed = purge_orphan_staging()
    logger.info("purged %s orphaned staging partitions or rows", removed)
    return removed


def enqueue_purge() -> None:
    """Queues the purge for the worker. Never raises: the orphans stay for the next purge, and the caller is a request."""
    from django_q.tasks import async_task

    from grow.workload.queue import request_maintenance
    from grow.workload.WorkerJob import WorkerJob

    if settings.GROW_BACKGROUND_BACKEND == "postgres":
        request_maintenance(WorkerJob.Kind.STAGING_PURGE)
        return
    try:
        async_task(purge_orphan_staging_task)
    except Exception:
        logger.exception("could not queue the staging purge; orphaned staging partitions wait for the next purge")


def delete_run_rows(models_: tuple[type[models.Model], ...], run_ids: list[int] | int) -> None:
    """Deletes the plain-table staging rows of `run_ids`; partitioned staging is dropped by `purge_orphan_staging`."""
    ids = [run_ids] if isinstance(run_ids, int) else run_ids
    for model in models_:
        if not is_partitioned(model):
            model._default_manager.filter(run_id__in=ids).delete()
