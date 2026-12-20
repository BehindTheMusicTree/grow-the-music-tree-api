import pytest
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
    """Re-add the nullable owner columns.

    Call it only from a test that runs pre-0218 migration code, in a non-transactional django_db test (its rollback
    removes the columns again) or with the ``owner_columns`` fixture (transactional tests flush data but do not roll
    back DDL, so the fixture drops them).
    """
    with connection.cursor() as cursor:
        for table in OWNER_TABLES:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS user_id integer NULL")


def drop_owner_columns():
    with connection.cursor() as cursor:
        for table in OWNER_TABLES:
            cursor.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS user_id")


@pytest.fixture
def owner_columns():
    restore_owner_columns()
    yield
    drop_owner_columns()
