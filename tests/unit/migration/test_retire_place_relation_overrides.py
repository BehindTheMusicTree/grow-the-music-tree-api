import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("grow", "0195_entity_period_splits_list")]
AFTER = [("grow", "0196_retire_place_relation_overrides")]


pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


class TestRetirePlaceRelationOverrides(TransactionTestCase):
    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_migration_deletes_list_rows_and_keeps_other_entries(self):
        apps = migrate(BEFORE)
        entries = apps.get_model("grow", "CurationEntry").objects
        kept = entries.create(list_name="entity_exclusions", key="Q1", values={"entity_id": "Q1"})
        entries.create(
            list_name="place_relation_overrides",
            key="Q1\tQ2",
            values={"child_entity_id": "Q1", "parent_entity_id": "Q2", "extent": "full", "reason": "r"},
        )
        apps.get_model("grow", "CurationReviewItem").objects.create(
            list_name="place_relation_overrides", key="Q1\tQ2", column="child_entity_id", item_id="Q1", reason="r"
        )

        apps = migrate(AFTER)

        assert apps.get_model("grow", "CurationEntry").objects.filter(pk=kept.pk).exists()
        assert not (
            apps.get_model("grow", "CurationEntry").objects.filter(list_name="place_relation_overrides").exists()
        )
        assert not (
            apps.get_model("grow", "CurationReviewItem").objects.filter(list_name="place_relation_overrides").exists()
        )
