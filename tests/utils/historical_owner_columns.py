from django.db import connection

# Columns that migration 0218 dropped from the catalogue tables. Migration code written before 0218 still reads or
# writes them, so a test that runs that code restores them first.
OWNER_TABLES = (
    "grow_album",
    "grow_artist",
    "grow_criteria",
    "grow_curation_entry",
    "grow_genre_edge_rule",
    "grow_history_entry",
    "grow_play",
    "grow_bulk_import_run",
    "grow_import_attempt",
)


def restore_owner_columns():
    """Re-add the nullable owner columns for the current test.

    Call it only from a test that runs pre-0218 migration code. It adds no constraint or index, and the test's
    transaction rollback removes the columns again, so the head schema seen by the other tests is unchanged.
    """
    with connection.cursor() as cursor:
        for table in OWNER_TABLES:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS user_id integer NULL")
