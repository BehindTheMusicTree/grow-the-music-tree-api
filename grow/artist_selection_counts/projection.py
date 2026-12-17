"""Build, measure and maintain the artist selection buckets (#857). The shared SQL lives in `sql_v1`."""

import logging
from time import perf_counter

from django.db import connection, transaction
from django.utils import timezone

from grow.artist_selection_counts import sql_v1 as sql
from grow.artist_selection_counts.models import ArtistSelectionCount, ArtistSelectionPolicy, ArtistSelectionState
from grow.bulk_import.analyze import analyze
from grow.genre_music.source_gate import lock_catalogue_sources
from grow.genre_selection_counts.projection import serial_scan
from grow.projection.fingerprint import fingerprint

WRITTEN_MODELS = (ArtistSelectionCount, ArtistSelectionPolicy, ArtistSelectionState)
# Above this many tracks in one merge, the capture costs more than a rebuild saves. The merge then leaves the
# projection not ready, and readers fall back to the live aggregation until an operator rebuilds it.
MAX_MERGE_SCOPE = 2_000_000
NEW_TABLE = f"{sql.BASE}_new"
SCOPE = "artist_selection_scope"
BEFORE = "artist_selection_before"

logger = logging.getLogger("grow.bulk_import")


def current_fingerprint(cursor) -> str:
    return fingerprint(cursor, columns=sql.COLUMNS, projection=sql.PROJECTION, functions=sql.FUNCTIONS)


def measure() -> dict:
    """Time only the full projection. No gate, no swap, nothing written."""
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
        if if_stale and ArtistSelectionState.objects.filter(pk=1, ready=True, fingerprint=digest).exists():
            cursor.execute("SELECT set_config('lock_timeout', %s, true)", [previous])
            return "already current"
        # One scan of the catalogue feeds both the policy dictionary and the buckets.
        cursor.execute(f"CREATE TEMP TABLE {sql.FINE_TEMP} ON COMMIT DROP AS {sql.fine(sql.source())}")
        cursor.execute(f"""INSERT INTO {sql.POLICY} (policy)
            SELECT DISTINCT policy FROM {sql.FINE_TEMP} WHERE policy IS NOT NULL AND policy <> '{{}}'::jsonb
            ON CONFLICT DO NOTHING""")
        # The new table gets its own identity, so the old table can be dropped without touching its sequence.
        cursor.execute(f"DROP TABLE IF EXISTS {NEW_TABLE}")
        cursor.execute(
            f"CREATE TABLE {NEW_TABLE} (LIKE {sql.BASE} INCLUDING DEFAULTS INCLUDING IDENTITY INCLUDING CONSTRAINTS)"
        )
        cursor.execute(f"INSERT INTO {NEW_TABLE} ({sql.COLUMNS}) {sql.buckets(sql.FINE_TEMP)} ORDER BY 1, 2")
        rows = cursor.rowcount
        # Constraints are built after the fill, much faster than maintaining them row by row.
        cursor.execute(f"""ALTER TABLE {NEW_TABLE} ADD CONSTRAINT {sql.BASE}_new_pkey PRIMARY KEY (id),
            ADD CONSTRAINT artist_selection_bucket_new UNIQUE NULLS NOT DISTINCT (artist_id, node_id)""")
        cursor.execute(f"""SELECT coalesce(sum(catalogue), 0), (
            SELECT count(*) FROM {sql.CREDIT} c JOIN {sql.SONG} s ON s.track_id = c.track_id
            JOIN {sql.TRACK} t ON t.uuid = s.track_id WHERE t.user_id IS NULL
        ) FROM {NEW_TABLE}""")
        total, expected = cursor.fetchone()
        if total != expected:
            raise ValueError(f"Catalogue conservation failed: {total} projected, {expected} credited songs")
        cursor.execute(f"DROP TABLE {sql.BASE}")
        cursor.execute(f"ALTER TABLE {NEW_TABLE} RENAME TO {sql.BASE}")
        cursor.execute(f"ALTER TABLE {sql.BASE} RENAME CONSTRAINT {sql.BASE}_new_pkey TO {sql.BASE}_pkey")
        cursor.execute(
            f"ALTER TABLE {sql.BASE} RENAME CONSTRAINT artist_selection_bucket_new TO artist_selection_bucket"
        )
        ArtistSelectionState.objects.update_or_create(
            pk=1, defaults={"ready": True, "fingerprint": digest, "rebuilt_on": timezone.now()}
        )
        analyze(WRITTEN_MODELS)
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [previous])
        return (
            f"rebuilt buckets={rows} credits={total} fingerprint={digest} "
            f"gate_ms_before_commit={(perf_counter() - started) * 1000:.0f}"
        )


class MergeMaintenance:
    """Keeps the buckets exact across one song import, by capture and compare (#857 decision 6).

    `begin` hides readiness for the merge's transaction, so the statement triggers stay out. Each `capture` stores the
    contributions of the tracks it has not seen yet, before the merge writes them. `finish` applies the difference
    between the final contributions of the same tracks and the captured ones, then marks the projection ready again.
    A rollback restores readiness and buckets together.
    """

    def __init__(self, cursor):
        self.cursor = cursor
        self.abandoned = False
        self.size = 0
        self.ms = 0.0

    @classmethod
    def begin(cls, cursor) -> MergeMaintenance | None:
        cursor.execute(f"UPDATE {sql.STATE} SET ready = false WHERE id = 1 AND ready RETURNING id")
        if cursor.fetchone() is None:
            return None
        cursor.execute(f"CREATE TEMP TABLE {SCOPE} (track_id uuid PRIMARY KEY) ON COMMIT DROP")
        cursor.execute(
            f"CREATE TEMP TABLE {BEFORE} (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DROP"
        )
        return cls(cursor)

    def capture(self, track_ids_sql: str, label: str) -> None:
        if self.abandoned:
            return
        started = perf_counter()
        self.cursor.execute(f"""WITH added AS (
                INSERT INTO {SCOPE} SELECT DISTINCT track_id FROM ({track_ids_sql}) x
                ON CONFLICT DO NOTHING RETURNING track_id
            ) INSERT INTO {BEFORE} (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM ({sql.fine(sql.source(tracks="SELECT track_id FROM added"))}) f""")
        self.cursor.execute(f"SELECT count(*) FROM {SCOPE}")
        (size,) = self.cursor.fetchone()
        if size > MAX_MERGE_SCOPE:
            self.abandoned = True
            self.cursor.execute(f"DELETE FROM {SCOPE}")
            self.cursor.execute(f"DELETE FROM {BEFORE}")
            self.size = size
            logger.warning("artist selection counts scope over %s tracks (%s): not maintained", MAX_MERGE_SCOPE, label)
        self.ms += (perf_counter() - started) * 1000

    def finish(self) -> dict:
        """Applies the difference and returns the merge step timing entry (captures included)."""
        started = perf_counter()
        if self.abandoned:
            # Readiness stays false: readers fall back, and an operator rebuilds it in a window.
            return self._entry(invalidated=True)
        self.cursor.execute(f"DO $$ BEGIN {sql.ENSURE_DELTA} END $$")
        self.cursor.execute(f"""INSERT INTO pg_temp.{sql.DELTA} (artist_id, node_id, policy, n)
            SELECT artist_id, node_id, policy, sum(n)::bigint FROM (
                SELECT artist_id, node_id, policy, n FROM ({sql.fine(sql.source(tracks=f"SELECT track_id FROM {SCOPE}"))}) final
                UNION ALL SELECT artist_id, node_id, policy, -n FROM {BEFORE}
            ) changes GROUP BY artist_id, node_id, policy HAVING sum(n) <> 0""")
        self.cursor.execute("SELECT grow_artist_selection_apply()")
        self.cursor.execute(f"UPDATE {sql.STATE} SET ready = true WHERE id = 1 AND NOT ready")
        if self.cursor.rowcount != 1:
            raise RuntimeError("Lost artist selection projection state during import")
        self.cursor.execute(f"DROP TABLE {SCOPE}, {BEFORE}")
        self.ms += (perf_counter() - started) * 1000
        return self._entry(invalidated=False)

    def _entry(self, *, invalidated: bool) -> dict:
        return {
            "label": "artist_selection_counts",
            "rowcount": -1,
            "ms": int(self.ms),
            "invalidated": invalidated,
            "scope": self.size,
        }
