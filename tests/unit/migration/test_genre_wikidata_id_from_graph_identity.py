from uuid import uuid4

import pytest
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from tests.utils.pre_retirement_db import discard_genres

BEFORE = "0224_review_item_root_reasons"
AFTER = "0226_genre_wikidata_id_from_graph_identity"


pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def _apps(name: str):
    return MigrationExecutor(connection).loader.project_state([("grow", name)]).apps


class TestCase(TransactionTestCase):
    def tearDown(self):
        discard_genres()
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_fills_wikidata_id_of_bound_genres_only(self):
        call_command("migrate", "grow", BEFORE, verbosity=0)
        apps = _apps(BEFORE)
        Genre = apps.get_model("grow", "Genre")
        criteria_type = Genre._meta.get_field("type").related_model
        type_, _ = criteria_type.objects.get_or_create(pk=0, defaults={"label": "genre"})
        node_model = Genre._meta.get_field("graph_node").related_model
        dataset_model = node_model._meta.get_field("dataset").related_model
        dataset = dataset_model.objects.create(key="grow", contract_version=6, curation_exported_on=timezone.now())
        node = node_model.objects.create(
            dataset=dataset, identity="LOCAL:bound", is_umbrella=False, is_overview=False, state="global"
        )
        for name, graph_node, wikidata_id in (("Bound", node, None), ("Unbound", None, "Q1")):
            pk = uuid4()
            genre = Genre(uuid=pk, criteria_ptr_id=pk, root_id=pk, _name=name, type=type_, wikidata_id=wikidata_id)
            if graph_node:
                genre.graph_node = graph_node
                genre.genre_graph_id = graph_node.identity
            genre.save()

        call_command("migrate", "grow", AFTER, verbosity=0)

        stored = _apps(AFTER).get_model("grow", "Genre").objects.values_list("_name", "wikidata_id")
        assert dict(stored) == {"Bound": "LOCAL:bound", "Unbound": "Q1"}
