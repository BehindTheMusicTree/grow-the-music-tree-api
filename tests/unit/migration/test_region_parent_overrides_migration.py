from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = "0207_drop_region_map_hidden_regions_checksum"
AFTER = "0208_region_parent_overrides_curation_list"
LIST_NAME = "region_parent_overrides"


def _apps(name: str):
    return MigrationExecutor(connection).loader.project_state([("grow", name)]).apps


class TestCase(TransactionTestCase):
    def setUp(self):
        super().setUp()
        MigrationExecutor(connection).migrate([("grow", BEFORE)])

    def tearDown(self):
        # The flush that follows only knows the current models: leave the schema at the leaf migration.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def _create_entry(self) -> None:
        model = _apps(AFTER).get_model("grow", "CurationEntry")
        model.objects.create(list_name=LIST_NAME, key="Q1:Q2", values={"start_year": None})

    def test_reverse_refuses_while_a_region_parent_row_exists(self):
        call_command("migrate", "grow", AFTER, verbosity=0)
        self._create_entry()

        with self.assertRaisesMessage(RuntimeError, f"1 {LIST_NAME} rows exist"):
            call_command("migrate", "grow", BEFORE, verbosity=0)

        # The refusal is raised before any schema change, so the list is still registered.
        assert _apps(AFTER).get_model("grow", "CurationEntry").objects.filter(list_name=LIST_NAME).exists()

    def test_reverse_succeeds_once_the_rows_are_gone(self):
        call_command("migrate", "grow", AFTER, verbosity=0)
        self._create_entry()
        _apps(AFTER).get_model("grow", "CurationEntry").objects.filter(list_name=LIST_NAME).delete()

        call_command("migrate", "grow", BEFORE, verbosity=0)
