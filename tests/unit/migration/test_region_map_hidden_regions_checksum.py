import gzip

import pytest
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = "0206_artist_selection_counts"
AFTER = "0207_drop_region_map_hidden_regions_checksum"
INDEX_SHA = "a" * 64
HIDDEN_SHA = "b" * 64


pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def _apps(name: str):
    return MigrationExecutor(connection).loader.project_state([("grow", name)]).apps


def _snapshot_columns() -> set[str]:
    with connection.cursor() as cursor:
        return {
            column.name for column in connection.introspection.get_table_description(cursor, "grow_region_map_snapshot")
        }


class TestCase(TransactionTestCase):
    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate([("grow", BEFORE)])

    def tearDown(self):
        # The flush that follows only knows the current models: leave the schema at the leaf migration.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def _store(self, *shas: str) -> None:
        apps = _apps(BEFORE)
        for sha256 in shas:
            body = gzip.compress(b"{}")
            apps.get_model("grow", "RegionMapFile").objects.create(sha256=sha256, body=body, size=len(body))

    def test_drops_the_column_on_an_empty_database(self):
        call_command("migrate", "grow", AFTER, verbosity=0)

        assert "hidden_regions_checksum" not in _snapshot_columns()

    def test_drops_the_column_when_the_stored_files_are_the_snapshot_files(self):
        self._store(INDEX_SHA, HIDDEN_SHA)
        _apps(BEFORE).get_model("grow", "RegionMapSnapshot").objects.create(
            checksum=INDEX_SHA, hidden_regions_checksum=HIDDEN_SHA
        )

        call_command("migrate", "grow", AFTER, verbosity=0)

        assert "hidden_regions_checksum" not in _snapshot_columns()

    def test_reverse_restores_the_hidden_checksum_of_the_separate_v1_file(self):
        self._store(INDEX_SHA, HIDDEN_SHA)
        _apps(BEFORE).get_model("grow", "RegionMapSnapshot").objects.create(
            checksum=INDEX_SHA, hidden_regions_checksum=HIDDEN_SHA
        )
        call_command("migrate", "grow", AFTER, verbosity=0)

        call_command("migrate", "grow", BEFORE, verbosity=0)

        snapshot = _apps(BEFORE).get_model("grow", "RegionMapSnapshot").objects.get()
        assert snapshot.hidden_regions_checksum == HIDDEN_SHA

    def test_refuses_an_orphaned_file_and_keeps_the_column(self):
        self._store(INDEX_SHA, HIDDEN_SHA, "c" * 64)
        _apps(BEFORE).get_model("grow", "RegionMapSnapshot").objects.create(
            checksum=INDEX_SHA, hidden_regions_checksum=HIDDEN_SHA
        )

        with self.assertRaisesRegex(RuntimeError, "differ from snapshot files"):
            call_command("migrate", "grow", AFTER, verbosity=0)

        assert "hidden_regions_checksum" in _snapshot_columns()
        assert _apps(BEFORE).get_model("grow", "RegionMapFile").objects.count() == 3
        # Without this, the leaf migration that `tearDown` applies would refuse the same orphan.
        _apps(BEFORE).get_model("grow", "RegionMapFile").objects.filter(sha256="c" * 64).delete()

    def test_refuses_a_hidden_checksum_equal_to_the_index_and_keeps_the_column(self):
        self._store(INDEX_SHA)
        _apps(BEFORE).get_model("grow", "RegionMapSnapshot").objects.create(
            checksum=INDEX_SHA, hidden_regions_checksum=INDEX_SHA
        )

        with self.assertRaisesRegex(RuntimeError, "repeats its checksum"):
            call_command("migrate", "grow", AFTER, verbosity=0)

        assert "hidden_regions_checksum" in _snapshot_columns()
        # Without this, the leaf migration that `tearDown` applies would refuse the same snapshot.
        _apps(BEFORE).get_model("grow", "RegionMapSnapshot").objects.update(hidden_regions_checksum=None)

    def test_reverse_refuses_a_version_2_index(self):
        body = gzip.compress(b'{"schemaVersion": 2}')
        _apps(BEFORE).get_model("grow", "RegionMapFile").objects.create(sha256=INDEX_SHA, body=body, size=len(body))
        _apps(BEFORE).get_model("grow", "RegionMapSnapshot").objects.create(checksum=INDEX_SHA)
        call_command("migrate", "grow", AFTER, verbosity=0)

        with self.assertRaisesRegex(RuntimeError, "version 2"):
            call_command("migrate", "grow", BEFORE, verbosity=0)

        assert "hidden_regions_checksum" not in _snapshot_columns()

    def test_reverse_refuses_a_snapshot_without_its_index(self):
        self._store(INDEX_SHA, HIDDEN_SHA)
        _apps(BEFORE).get_model("grow", "RegionMapSnapshot").objects.create(
            checksum=INDEX_SHA, hidden_regions_checksum=HIDDEN_SHA
        )
        call_command("migrate", "grow", AFTER, verbosity=0)
        _apps(BEFORE).get_model("grow", "RegionMapFile").objects.filter(sha256=INDEX_SHA).delete()

        with self.assertRaisesRegex(RuntimeError, "has no stored index"):
            call_command("migrate", "grow", BEFORE, verbosity=0)

        assert "hidden_regions_checksum" not in _snapshot_columns()

    def test_reverse_refuses_more_than_one_file_besides_the_index(self):
        self._store(INDEX_SHA, HIDDEN_SHA)
        _apps(BEFORE).get_model("grow", "RegionMapSnapshot").objects.create(
            checksum=INDEX_SHA, hidden_regions_checksum=HIDDEN_SHA
        )
        call_command("migrate", "grow", AFTER, verbosity=0)
        self._store("c" * 64)

        with self.assertRaisesRegex(RuntimeError, "at most one file besides the index"):
            call_command("migrate", "grow", BEFORE, verbosity=0)

        assert "hidden_regions_checksum" not in _snapshot_columns()
