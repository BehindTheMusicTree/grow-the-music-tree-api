from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from the_music_tree_grow_contracts.curation_lists import ITEM_ID_COLUMNS

BEFORE = "0240_guard_genre_view_weight_token"
AFTER = "0241_drop_genre_not_in_graph_reason"


def _items(migration: str):
    state = MigrationExecutor(connection).loader.project_state([("grow", migration)])
    return state.apps.get_model("grow", "CurationReviewItem").objects


def _create(migration: str, reason: str) -> None:
    _items(migration).create(column=sorted(ITEM_ID_COLUMNS)[0], item_id="Q1", reason=reason)


class TestCase(TransactionTestCase):
    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_existing_alerts_are_deleted_and_the_reason_is_no_longer_accepted(self):
        call_command("migrate", "grow", BEFORE, verbosity=0)
        _create(BEFORE, "genre_not_in_graph")
        _create(BEFORE, "unexpected_root")

        call_command("migrate", "grow", AFTER, verbosity=0)

        assert list(_items(AFTER).values_list("reason", flat=True)) == ["unexpected_root"]
        with self.assertRaises(IntegrityError), transaction.atomic():
            _create(AFTER, "genre_not_in_graph")
        call_command("migrate", "grow", BEFORE, verbosity=0)
