import importlib
from unittest.mock import patch

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("grow", "0208_region_parent_overrides_curation_list")]
AFTER = [("grow", "0209_genre_merge_operation")]
migration = importlib.import_module("grow.migrations.0209_genre_merge_operation")


pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


class TestGenreMergeOperation(TransactionTestCase):
    def tearDown(self):
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM grow_curation_entry WHERE list_name = 'genre_merges'")
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def _rule(self, apps, source, target):
        Entry = apps.get_model("grow", "CurationEntry")
        values = {"decision_id": f"{source}-{target}", "decision_source": "test"}
        return Entry.objects.create(list_name="genre_merges", key=f"{source}\t{target}", values=values, reason="r")

    def test_unreviewed_rule_stops_the_migration_without_writing(self):
        apps = migrate(BEFORE)
        rule = self._rule(apps, "LOCAL:unreviewed-genre", "Q1")

        with pytest.raises(RuntimeError, match="LOCAL:unreviewed-genre"):
            migration.forwards(apps, None)

        rule.refresh_from_db()
        assert "operation" not in rule.values

    def test_reviewed_rule_gets_its_operation_once_and_reruns_change_nothing(self):
        apps = migrate(BEFORE)
        rule = self._rule(apps, "LOCAL:underground-electronic", "Q7883674")
        reviewed = {("LOCAL:underground-electronic", "Q7883674"): "replace"}

        with patch.object(migration, "REVIEWED_MERGE_OPERATIONS", reviewed):
            migration.forwards(apps, None)
            migration.forwards(apps, None)

        rule.refresh_from_db()
        assert rule.values == {
            "decision_id": "LOCAL:underground-electronic-Q7883674",
            "decision_source": "test",
            "operation": "replace",
        }
        assert rule.reason == "r"

    def test_shipped_mapping_is_the_staging_review(self):
        assert migration.REVIEWED_MERGE_OPERATIONS == {
            ("LOCAL:underground-electronic", "Q7883674"): "replace",
            ("Q21006606", "Q188994"): "merge",
        }

    def test_migration_applies_on_the_real_leaf_with_no_rules(self):
        migrate(AFTER)
        assert not migrate(AFTER).get_model("grow", "CurationEntry").objects.filter(list_name="genre_merges").exists()
