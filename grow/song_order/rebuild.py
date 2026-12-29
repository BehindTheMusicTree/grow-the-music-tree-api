from django.db import connection, transaction
from django.utils import timezone

from grow.model.song_order.SongOrderState import SongOrderState
from grow.projection.fingerprint import fingerprint
from grow.workload.admission import admitted

from .projection import COLUMNS, DRIFT, PROJECTION, TABLE

NEW_TABLE = f"{TABLE}_build"


def current_fingerprint(cursor) -> str:
    return fingerprint(cursor, columns=COLUMNS, projection=PROJECTION, functions=())


@admitted
def rebuild_song_order() -> int:
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"LOCK TABLE {TABLE} IN EXCLUSIVE MODE")
        cursor.execute("SELECT conname FROM pg_constraint WHERE conrelid = %s::regclass AND contype = 'p'", [TABLE])
        (primary_key,) = cursor.fetchone()
        cursor.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = current_schema() AND tablename = %s"
            " AND indexname <> %s ORDER BY indexname",
            [TABLE, primary_key],
        )
        indexes = cursor.fetchall()
        cursor.execute(f"CREATE TABLE {NEW_TABLE} (LIKE {TABLE} INCLUDING DEFAULTS)")
        # Default grants should match the live table; never publish a table with changed access.
        cursor.execute(
            """SELECT count(DISTINCT (relowner, ARRAY(
                SELECT grant_entry::text FROM unnest(coalesce(relacl, acldefault('r', relowner))) grant_entry
                ORDER BY grant_entry::text
            ))) = 1 FROM pg_class WHERE oid IN (%s::regclass, %s::regclass)""",
            [TABLE, NEW_TABLE],
        )
        if not cursor.fetchone()[0]:
            raise ValueError("Song order rebuild would change table ownership or grants")
        cursor.execute(f"INSERT INTO {NEW_TABLE} ({COLUMNS}) {PROJECTION}")
        rows = cursor.rowcount
        # Build after filling, then publish the whole configuration together.
        cursor.execute(f"ALTER TABLE {NEW_TABLE} ADD CONSTRAINT {primary_key}_build PRIMARY KEY (song_id)")
        for name, definition in indexes:
            prefix, separator, keys = definition.partition(" USING ")
            if not separator or prefix.split(" ON ", 1)[-1].rsplit(".", 1)[-1] != TABLE:
                raise RuntimeError(f"Unexpected song order index definition: {definition}")
            kind = prefix.split(f" INDEX {name} ON ", 1)[0]
            if kind not in {"CREATE", "CREATE UNIQUE"}:
                raise RuntimeError(f"Unexpected song order index definition: {definition}")
            cursor.execute(f"{kind} INDEX {name}_build ON {NEW_TABLE} USING {keys}")
        cursor.execute(f"ANALYZE {NEW_TABLE}")
        cursor.execute(f"DROP TABLE {TABLE}")
        cursor.execute(f"ALTER TABLE {NEW_TABLE} RENAME TO {TABLE}")
        cursor.execute(f"ALTER TABLE {TABLE} RENAME CONSTRAINT {primary_key}_build TO {primary_key}")
        for name, _ in indexes:
            cursor.execute(f"ALTER INDEX {name}_build RENAME TO {name}")
        SongOrderState.objects.update_or_create(
            pk=1,
            defaults={"ready": True, "rebuilt_on": timezone.now(), "fingerprint": current_fingerprint(cursor)},
        )
    return rows


def check_song_order() -> dict[str, int]:
    with connection.cursor() as cursor:
        if not SongOrderState.objects.filter(pk=1, ready=True, fingerprint=current_fingerprint(cursor)).exists():
            raise ValueError("Song order projection is not ready for the current definition; run rebuild_song_order")
        cursor.execute(DRIFT)
        missing, orphaned, stale = cursor.fetchone()
    return {"missing": missing, "orphaned": orphaned, "stale": stale}
