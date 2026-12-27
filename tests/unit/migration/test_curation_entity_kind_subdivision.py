import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("grow", "0232_song_search_title_rank_index")]
AFTER = [("grow", "0233_curation_entity_kind_subdivision")]
LIST_NAMES = ("entity_additions", "entity_period_splits")

pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


class TestCurationEntityKindSubdivision(TransactionTestCase):
    def setUp(self):
        self.entries = migrate(BEFORE).get_model("grow", "CurationEntry").objects
        self.entries.filter(list_name__in=LIST_NAMES).delete()

    def tearDown(self):
        self.entries.filter(list_name__in=LIST_NAMES).delete()
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def _add(self, list_name, key, kind):
        return self.entries.create(list_name=list_name, key=key, values={"entity_kind": kind, "note": "n"}, reason="r")

    def test_admin_unit_becomes_subdivision_in_both_lists_and_back(self):
        renamed = [self._add(list_name, "Q1", "admin_unit") for list_name in LIST_NAMES]
        city = self._add("entity_additions", "Q2", "city")

        entries = migrate(AFTER).get_model("grow", "CurationEntry").objects

        for entry in renamed:
            assert entries.get(pk=entry.pk).values == {"entity_kind": "subdivision", "note": "n"}
        assert entries.get(pk=city.pk).values["entity_kind"] == "city"

        entries = migrate(BEFORE).get_model("grow", "CurationEntry").objects

        for entry in renamed:
            assert entries.get(pk=entry.pk).values["entity_kind"] == "admin_unit"
