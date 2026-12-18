"""Migration 0027 converts stored contract 5 graphs to ``isOverview`` and gives overviews a state."""

from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

APP = "the_music_tree_genre_kit"
BEFORE = (APP, "0026_global_three_relations")
AFTER = (APP, "0027_graph_contract_6")
EVIDENCE = {"decisionId": "migration", "source": "fixture", "rationale": "contract migration"}


def payload_v5():
    return {
        "contractVersion": 5,
        "curationExportedOn": "2026-11-14T00:00:00Z",
        "nodes": [
            {"id": "LOCAL:dub", "name": "Dub", "kind": "genre"},
            {
                "id": "LOCAL:france",
                "name": "France",
                "kind": "overview",
                "isUmbrella": True,
                "overviewType": "current",
                "overviewProvenance": EVIDENCE,
            },
        ],
        "relations": [
            {"childId": "LOCAL:dub", "parentId": "LOCAL:france", "type": "classification", "provenance": EVIDENCE}
        ],
        "globalRoots": [],
    }


def payload_v6():
    payload = payload_v5()
    payload["contractVersion"] = 6
    for node in payload["nodes"]:
        node["isOverview"] = node.pop("kind") == "overview"
    return payload


def migrate(target):
    """Return the historical models at ``target``."""
    MigrationExecutor(connection).migrate([target])
    return MigrationExecutor(connection).loader.project_state(target).apps


@pytest.mark.django_db(transaction=True)
def test_contract_6_migration_converts_stored_graphs_and_overview_states():
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        old = migrate(BEFORE)
        dataset = old.get_model(APP, "GenreGraphDataset").objects.create(key="contract", payload=payload_v5())
        revision = uuid4()
        old.get_model(APP, "GenreGraphRevision").objects.create(
            dataset=dataset, revision=revision, payload=payload_v5()
        )
        nodes = old.get_model(APP, "GenreGraphNode")
        nodes.objects.create(dataset=dataset, identity="LOCAL:france", is_umbrella=True, state=None)
        nodes.objects.create(dataset=dataset, identity="LOCAL:dub", is_umbrella=False, state="regional")

        new = migrate(AFTER)
        stored = new.get_model(APP, "GenreGraphDataset").objects.get(pk="contract")
        archived = new.get_model(APP, "GenreGraphRevision").objects.get(revision=revision)
        assert stored.payload == archived.payload == payload_v6()
        states = dict(new.get_model(APP, "GenreGraphNode").objects.values_list("identity", "state"))
        assert states == {"LOCAL:france": "regional", "LOCAL:dub": "regional"}
        with pytest.raises(IntegrityError, match="immutable"), transaction.atomic():
            new.get_model(APP, "GenreGraphRevision").objects.update(payload={})
        with pytest.raises(IntegrityError, match="identity is immutable"), transaction.atomic():
            new.get_model(APP, "GenreGraphNode").objects.update(identity="LOCAL:other")

        old = migrate(BEFORE)
        assert old.get_model(APP, "GenreGraphDataset").objects.get(pk="contract").payload == payload_v5()
        assert old.get_model(APP, "GenreGraphRevision").objects.get(revision=revision).payload == payload_v5()
        states = dict(old.get_model(APP, "GenreGraphNode").objects.values_list("identity", "state"))
        assert states == {"LOCAL:france": None, "LOCAL:dub": "regional"}
    finally:
        # Audit rows reject DELETE, which the transactional flush needs: empty them by unwinding the graph tables.
        executor = MigrationExecutor(connection)
        executor.recorder.record_unapplied(APP, "0024_restrict_regional_access")
        MigrationExecutor(connection).migrate([(APP, "0015_trackplaylistrel_playlist_genre_pos_idx")])
        MigrationExecutor(connection).migrate(latest)
