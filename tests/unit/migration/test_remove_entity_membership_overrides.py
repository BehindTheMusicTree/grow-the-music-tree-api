import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("grow", "0188_remove_cultural_role_lists")]
AFTER = [("grow", "0189_remove_entity_membership_overrides")]


pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


class TestRemoveEntityMembershipOverrides(TransactionTestCase):
    def tearDown(self):
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM grow_curation_entry WHERE list_name = 'entity_membership_overrides'")
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_migration_deletes_review_items_and_keeps_other_entries(self):
        apps = migrate(BEFORE)
        entries = apps.get_model("grow", "CurationEntry").objects
        kept = entries.create(list_name="entity_exclusions", key="Q1", values={"entity_id": "Q1"})
        apps.get_model("grow", "CurationReviewItem").objects.create(
            list_name="entity_membership_overrides", key="Q1\tQ2", column="child_entity_id", item_id="Q1", reason="r"
        )

        apps = migrate(AFTER)

        assert apps.get_model("grow", "CurationEntry").objects.filter(pk=kept.pk).exists()
        assert (
            not apps.get_model("grow", "CurationReviewItem")
            .objects.filter(list_name="entity_membership_overrides")
            .exists()
        )

    def test_migration_refuses_while_an_entry_remains(self):
        apps = migrate(BEFORE)
        entries = apps.get_model("grow", "CurationEntry").objects
        entry = entries.create(list_name="entity_membership_overrides", key="Q1\tQ2", values={})

        with pytest.raises(RuntimeError, match="Delete every entity_membership_overrides entry"):
            migrate(AFTER)

        assert entries.filter(pk=entry.pk).exists()
