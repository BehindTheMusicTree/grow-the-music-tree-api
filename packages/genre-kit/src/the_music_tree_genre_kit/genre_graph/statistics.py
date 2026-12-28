"""Refresh statistics after a publication materially changes a table."""

from django.db import connection
from django.db.backends.utils import CursorWrapper


def analyze_changed_tables(cursor: CursorWrapper, changes: dict[str, int]) -> None:
    changed = {table: count for table, count in changes.items() if count > 0}
    if not changed:
        return
    # Resolve OIDs through the current search path, just as the writes do.
    cursor.execute(
        "SELECT name, reltuples FROM unnest(%s::text[]) name JOIN pg_class ON oid = name::regclass",
        [list(changed)],
    )
    # Leave small changes to autoanalyze; reltuples is negative without statistics.
    for table, rows in cursor.fetchall():
        if changed[table] * 10 >= rows:
            cursor.execute(f"ANALYZE {connection.ops.quote_name(table)}")
