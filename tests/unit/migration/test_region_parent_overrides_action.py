import pytest
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from the_music_tree_grow_contracts.curation_lists import ITEM_ID_COLUMNS

BEFORE = "0222_repair_place_anchoring_decisions"
AFTER = "0223_region_parent_overrides_action"
LIST_NAME = "region_parent_overrides"


pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def _model(name: str):
    return MigrationExecutor(connection).loader.project_state([("grow", AFTER)]).apps.get_model("grow", name)


class TestCase(TransactionTestCase):
    def tearDown(self):
        self._clear()
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def _clear(self) -> None:
        for name in ("CurationEntry", "CurationReviewItem"):
            _model(name).objects.filter(list_name=LIST_NAME).delete()

    def _create_entry(self) -> None:
        _model("CurationEntry").objects.create(list_name=LIST_NAME, key="Q1:Q2", values={})

    def _create_review_item(self) -> None:
        _model("CurationReviewItem").objects.create(
            list_name=LIST_NAME, key="Q1:Q2", column=sorted(ITEM_ID_COLUMNS)[0], item_id="Q1", reason="missing"
        )

    def _assert_refused(self, start: str, target: str) -> None:
        for create in (self._create_entry, self._create_review_item):
            with self.subTest(create=create.__name__):
                self._clear()
                call_command("migrate", "grow", start, verbosity=0)
                create()

                with self.assertRaisesMessage(RuntimeError, f"1 {LIST_NAME} rows exist"):
                    call_command("migrate", "grow", target, verbosity=0)

    def test_apply_refuses_while_a_row_exists(self):
        self._assert_refused(BEFORE, AFTER)

    def test_reverse_refuses_while_a_row_exists(self):
        self._assert_refused(AFTER, BEFORE)

    def test_apply_and_reverse_pass_on_an_empty_list(self):
        call_command("migrate", "grow", BEFORE, verbosity=0)
        call_command("migrate", "grow", AFTER, verbosity=0)
        call_command("migrate", "grow", BEFORE, verbosity=0)
