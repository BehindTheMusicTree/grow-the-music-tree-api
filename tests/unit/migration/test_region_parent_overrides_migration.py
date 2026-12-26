import pytest
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from the_music_tree_grow_contracts.curation_lists import ITEM_ID_COLUMNS

BEFORE = "0207_drop_region_map_hidden_regions_checksum"
AFTER = "0208_region_parent_overrides_curation_list"
LIST_NAME = "region_parent_overrides"


pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def _apps(name: str):
    return MigrationExecutor(connection).loader.project_state([("grow", name)]).apps


class TestCase(TransactionTestCase):
    def setUp(self):
        super().setUp()
        MigrationExecutor(connection).migrate([("grow", BEFORE)])

    def tearDown(self):
        # The flush that follows only knows the current models: leave the schema at the leaf migration.
        # 0223 refuses to apply over a stored region parent row.
        self._clear()
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def _create_entry(self) -> None:
        model = _apps(AFTER).get_model("grow", "CurationEntry")
        model.objects.create(list_name=LIST_NAME, key="Q1:Q2", values={"start_year": None})

    def _create_review_item(self) -> None:
        model = _apps(AFTER).get_model("grow", "CurationReviewItem")
        model.objects.create(
            list_name=LIST_NAME, key="Q1:Q2", column=sorted(ITEM_ID_COLUMNS)[0], item_id="Q1", reason="missing"
        )

    def _clear(self) -> None:
        for model in ("CurationEntry", "CurationReviewItem"):
            _apps(AFTER).get_model("grow", model).objects.filter(list_name=LIST_NAME).delete()

    def test_reverse_refuses_while_a_region_parent_row_exists(self):
        call_command("migrate", "grow", AFTER, verbosity=0)
        self._create_entry()

        with self.assertRaisesMessage(RuntimeError, f"1 {LIST_NAME} rows exist"):
            call_command("migrate", "grow", BEFORE, verbosity=0)

        # The refusal is raised before any schema change, so the list is still registered.
        assert _apps(AFTER).get_model("grow", "CurationEntry").objects.filter(list_name=LIST_NAME).exists()

    def test_reverse_refuses_on_a_review_item_alone(self):
        call_command("migrate", "grow", AFTER, verbosity=0)
        self._create_review_item()

        with self.assertRaisesMessage(RuntimeError, f"1 {LIST_NAME} rows exist"):
            call_command("migrate", "grow", BEFORE, verbosity=0)

    def test_reverse_counts_entries_and_review_items_together(self):
        call_command("migrate", "grow", AFTER, verbosity=0)
        self._create_entry()
        self._create_review_item()

        with self.assertRaisesMessage(RuntimeError, f"2 {LIST_NAME} rows exist"):
            call_command("migrate", "grow", BEFORE, verbosity=0)

    def test_reverse_succeeds_once_the_rows_are_gone(self):
        call_command("migrate", "grow", AFTER, verbosity=0)
        self._create_entry()
        self._create_review_item()
        self._clear()

        call_command("migrate", "grow", BEFORE, verbosity=0)
