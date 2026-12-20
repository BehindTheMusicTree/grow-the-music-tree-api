import importlib

from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.model.import_run.ImportRun import ImportRun
from tests.utils.AppTestCase import AppTestCase

BEFORE = "0213_import_actor_expand"
BEFORE_CONTRACTION = "0217_bump_genre_closure_version_without_owner"

# Migration 0218 drops the owner column of these tables; the kit tables keep theirs.
DROPPED_OWNER_TABLES = (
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
KIT_TABLES = (
    "the_music_tree_genre_kit_track",
    "the_music_tree_genre_kit_playlist",
    "the_music_tree_genre_kit_track_playlist_rel",
)
CONSTRAINTS = {f"{table}_no_catalogue_owner": True for table in KIT_TABLES}


def _constraints() -> dict[str, bool]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT conname, convalidated FROM pg_constraint WHERE conname LIKE '%%_no_catalogue_owner'")
        return dict(cursor.fetchall())


def _tables_with_owner_column(tables: tuple[str, ...]) -> list[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT table_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND column_name = 'user_id' AND table_name = ANY(%s) "
            "ORDER BY table_name",
            [list(tables)],
        )
        return [row[0] for row in cursor.fetchall()]


def _leaf_nodes():
    executor = MigrationExecutor(connection)
    return executor, executor.loader.graph.leaf_nodes()


class CatalogueOwnerColumnTestCase(AppTestCase):
    def test_kit_constraints_stay_validated_at_head(self):
        assert _constraints() == CONSTRAINTS

    def test_catalogue_tables_no_longer_have_an_owner_column(self):
        assert _tables_with_owner_column(DROPPED_OWNER_TABLES) == []

    def test_kit_tables_keep_their_owner_column(self):
        assert _tables_with_owner_column(KIT_TABLES) == sorted(KIT_TABLES)


class CatalogueOwnerMigrationTestCase(TransactionTestCase):
    def tearDown(self):
        # The flush that follows only knows the current models: leave the schema at the leaf migration.
        executor, leaves = _leaf_nodes()
        executor.migrate(leaves)
        super().tearDown()

    def test_reverse_drops_the_constraints_and_forward_validates_them_again(self):
        executor = MigrationExecutor(connection)
        executor.migrate([("grow", BEFORE)])
        assert _constraints() == {}

        executor, leaves = _leaf_nodes()
        executor.migrate(leaves)
        assert _constraints() == CONSTRAINTS

    def test_forward_refuses_an_import_run_still_holding_a_former_owner(self):
        run = BulkImportRun.objects.create(kind=ImportRun.Kind.ARTISTS)
        executor = MigrationExecutor(connection)
        executor.migrate([("grow", BEFORE_CONTRACTION)])
        with connection.cursor() as cursor:
            cursor.execute("UPDATE grow_bulk_import_run SET user_id = 7 WHERE id = %s", [run.pk])

        executor, leaves = _leaf_nodes()
        with self.assertRaisesMessage(DatabaseError, "former owner"):
            executor.migrate(leaves)

        # Clear the stale value so the tearDown can migrate to head.
        with connection.cursor() as cursor:
            cursor.execute("UPDATE grow_bulk_import_run SET user_id = NULL WHERE id = %s", [run.pk])
        executor, leaves = _leaf_nodes()
        executor.migrate(leaves)
        assert _tables_with_owner_column(DROPPED_OWNER_TABLES) == []


def test_forward_locks_the_import_tables_before_the_owner_guards():
    # Structural guard: the lock keeps a concurrent writer from committing a former owner between the check and the DROP.
    forward = importlib.import_module("grow.migrations.0218_drop_catalogue_owner_columns").FORWARD
    lock = next(i for i, sql in enumerate(forward) if sql.startswith("LOCK TABLE"))
    assert "IN ACCESS EXCLUSIVE MODE" in forward[lock]
    for table in ("grow_bulk_import_run", "grow_import_attempt"):
        assert table in forward[lock]
        guard = next(i for i, sql in enumerate(forward) if f"{table}.user_id holds a former owner" in sql)
        assert lock < guard


def test_forward_locks_the_attempt_table_before_the_run_table():
    # Same order as import finalization (attempt row, then run row): the reverse order deadlocks with it (#908).
    forward = importlib.import_module("grow.migrations.0218_drop_catalogue_owner_columns").FORWARD
    lock = next(sql for sql in forward if sql.startswith("LOCK TABLE"))
    assert lock.index("grow_import_attempt") < lock.index("grow_bulk_import_run")
