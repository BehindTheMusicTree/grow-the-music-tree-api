import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("grow", "0181_snake_case_graph_tables")]
AFTER = [("grow", "0182_entity_additions_country_kind")]
LIST_NAME = "entity_additions"


pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


class TestEntityAdditionsCountryKind(TransactionTestCase):
    def setUp(self):
        self.entries = migrate(BEFORE).get_model("grow", "CurationEntry").objects
        self.entries.filter(list_name=LIST_NAME).delete()

    def tearDown(self):
        self.entries.filter(list_name=LIST_NAME).delete()
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def _add(self, key, kind):
        return self.entries.create(list_name=LIST_NAME, key=key, values={"entity_kind": kind, "note": "n"}, reason="r")

    def test_historical_country_becomes_country_and_other_kinds_are_untouched(self):
        former = self._add("Q1", "historical_country")
        city = self._add("Q2", "city")

        entries = migrate(AFTER).get_model("grow", "CurationEntry").objects

        assert entries.get(pk=former.pk).values == {"entity_kind": "country", "note": "n"}
        assert entries.get(pk=city.pk).values["entity_kind"] == "city"
