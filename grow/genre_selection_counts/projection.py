from contextlib import contextmanager
from time import perf_counter

from django.db import connection, transaction
from django.utils import timezone

from grow.bulk_import.analyze import analyze
from grow.genre_music.source_gate import lock_catalogue_sources
from grow.genre_selection_counts import sql_v1 as sql
from grow.genre_selection_counts.models import GenreSelectionAdjustment, GenreSelectionCount, GenreSelectionState
from grow.projection.fingerprint import fingerprint

WRITTEN_MODELS = (GenreSelectionCount, GenreSelectionAdjustment, GenreSelectionState)
PUBLISH = f"""WITH candidate AS MATERIALIZED ({sql.PROJECTION}), adjustments AS (
    INSERT INTO {sql.ADJUSTMENT} (node_id, country, adjustment)
    SELECT node_id, country, adjustment FROM candidate WHERE country IS NOT NULL
) INSERT INTO {sql.BASE} (node_id, catalogue, unknown_playable, default_playable)
    SELECT node_id, catalogue, unknown_playable, default_playable FROM candidate WHERE country IS NULL"""


def current_fingerprint(cursor) -> str:
    return fingerprint(cursor, columns=sql.COLUMNS, projection=sql.PROJECTION, functions=sql.FUNCTIONS)


@contextmanager
def serial_scan():
    # Match the non-parallel INSERT plan: a parallel hash join on the full catalogue exhausts shared memory on staging.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SHOW max_parallel_workers_per_gather")
        previous = cursor.fetchone()[0]
        cursor.execute("SET LOCAL max_parallel_workers_per_gather = 0")
        yield cursor
        cursor.execute("SELECT set_config('max_parallel_workers_per_gather', %s, true)", [previous])


def measure() -> dict:
    """Time only the candidate query. No source gate, staging tables or publication."""
    with serial_scan() as cursor:
        cursor.execute(f"EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) {sql.PROJECTION}")
        report = cursor.fetchone()[0][0]
    plan = report["Plan"]
    return {
        "compute_ms": report["Execution Time"],
        "buckets": plan["Actual Rows"],
        "temp_blocks_written": plan["Temp Written Blocks"],
        "temp_blocks_read": plan["Temp Read Blocks"],
    }


def rebuild(*, if_stale: bool = False, lock_timeout_ms: int = 5000) -> str:
    if lock_timeout_ms <= 0:
        raise ValueError("A positive lock timeout is required")
    with serial_scan() as cursor:
        cursor.execute("SHOW lock_timeout")
        previous = cursor.fetchone()[0]
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [f"{lock_timeout_ms}ms"])
        lock_catalogue_sources()
        started = perf_counter()
        digest = current_fingerprint(cursor)
        if if_stale and GenreSelectionState.objects.filter(pk=1, ready=True, fingerprint=digest).exists():
            cursor.execute("SELECT set_config('lock_timeout', %s, true)", [previous])
            return "already current"
        cursor.execute(f"DELETE FROM {sql.ADJUSTMENT}")
        cursor.execute(f"DELETE FROM {sql.BASE}")
        cursor.execute(PUBLISH)
        cursor.execute(f"""SELECT coalesce(sum(catalogue), 0), (
            SELECT count(*) FROM {sql.SONG} s JOIN {sql.TRACK} t ON t.uuid = s.track_id WHERE t.user_id IS NULL
        ) FROM {sql.BASE}""")
        total, expected = cursor.fetchone()
        if total != expected:
            raise ValueError(f"Catalogue conservation failed: {total} projected, {expected} canonical songs")
        GenreSelectionState.objects.update_or_create(
            pk=1, defaults={"ready": True, "fingerprint": digest, "rebuilt_on": timezone.now()}
        )
        analyze(WRITTEN_MODELS)
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [previous])
        return (
            f"rebuilt songs={total} fingerprint={digest} gate_ms_before_commit={(perf_counter() - started) * 1000:.0f}"
        )


# The merge already owns the source gate. Hide readiness only inside that transaction: its rollback restores both the
# old data and marker. Old importers without this protocol still run the normal statement triggers.
def begin_import(cursor, *, delta: bool, run_id: int) -> bool:
    cursor.execute(f"UPDATE {sql.STATE} SET ready = false WHERE id = 1 AND ready RETURNING id")
    if cursor.fetchone() is None:
        return False
    if delta:
        cursor.execute(
            """CREATE TEMP TABLE selection_scope ON COMMIT DROP AS
            SELECT track_id FROM song_import UNION
            SELECT track_id FROM grow_song WHERE musicbrainz_recording_id IN (
                SELECT musicbrainz_id FROM grow_bulk_import_deletion WHERE run_id = %s)""",
            [run_id],
        )
        cursor.execute("ANALYZE selection_scope")
        cursor.execute(f"CREATE TEMP TABLE selection_before ON COMMIT DROP AS {SCOPED}")
    return True


SCOPED = sql.aggregate(f"{sql.source()} AND s.track_id IN (SELECT track_id FROM selection_scope)")


def finish_import(cursor, *, delta: bool) -> None:
    if delta:
        cursor.execute(f"""WITH changes AS (
            SELECT * FROM ({SCOPED}) final
            UNION ALL SELECT node_id, country, -catalogue, -unknown_playable, -default_playable, -adjustment
                FROM selection_before
        ), totals AS (
            SELECT node_id, country, sum(catalogue)::bigint AS catalogue, sum(unknown_playable)::bigint AS unknown_playable,
                sum(default_playable)::bigint AS default_playable, sum(adjustment)::bigint AS adjustment
            FROM changes GROUP BY node_id, country
        ) SELECT grow_selection_apply(jsonb_agg(to_jsonb(d))) FROM totals d
            WHERE (catalogue, unknown_playable, default_playable, adjustment) <> (0, 0, 0, 0)""")
        cursor.execute("DROP TABLE selection_before, selection_scope")
    else:
        # Avoid materializing the full catalogue twice. At this point publication and all stale deletes have completed.
        cursor.execute(f"DELETE FROM {sql.ADJUSTMENT}")
        cursor.execute(f"DELETE FROM {sql.BASE}")
        cursor.execute(PUBLISH)
    cursor.execute(f"UPDATE {sql.STATE} SET ready = true WHERE id = 1 AND NOT ready")
    if cursor.rowcount != 1:
        raise RuntimeError("Lost genre selection projection state during import")
