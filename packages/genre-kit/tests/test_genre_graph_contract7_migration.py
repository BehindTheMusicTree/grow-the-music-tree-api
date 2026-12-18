"""Migration 0028 retypes Gold succession edges to ``succession`` and recomputes overview umbrella flags."""

import importlib
from uuid import uuid4

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

APP = "the_music_tree_genre_kit"
BEFORE = (APP, "0027_graph_contract_6")
AFTER = (APP, "0028_graph_contract_7")
EVIDENCE = {"decisionId": "migration", "source": "fixture", "rationale": "contract migration"}
GOLD = {"decisionId": "gold:lineage-succession", "source": "fixture", "rationale": "succession"}


def overview(key, overview_type, umbrella):
    return {
        "id": f"LOCAL:{key}",
        "name": key,
        "isOverview": True,
        "isUmbrella": umbrella,
        "overviewType": overview_type,
        "overviewProvenance": EVIDENCE,
    }


def relation(child, parent, kind, provenance=EVIDENCE):
    return {"childId": f"LOCAL:{child}", "parentId": f"LOCAL:{parent}", "type": kind, "provenance": provenance}


def payload(version):
    """``ussr`` has only a succession child: umbrella in contract 6, not in contract 7."""
    v7 = version == 7
    succession = "succession" if v7 else "classification"
    return {
        "contractVersion": version,
        "curationExportedOn": "2026-11-14T00:00:00Z",
        "nodes": [
            overview("russia", "current", True),
            overview("ussr", "historical", not v7),
            overview("old", "historical", True),
            overview("empire", "historical", False),
            {"id": "LOCAL:dub", "name": "Dub", "isOverview": False},
        ],
        "relations": [
            relation("ussr", "russia", succession, GOLD),
            relation("old", "ussr", succession, GOLD),
            relation("empire", "russia", "classification"),
            relation("dub", "old", "classification"),
        ],
        "globalRoots": [],
    }


def migrate(target):
    MigrationExecutor(connection).migrate([target])
    return MigrationExecutor(connection).loader.project_state(target).apps


def test_conversions_retype_only_gold_overview_edges_and_round_trip():
    migration = importlib.import_module("the_music_tree_genre_kit.migrations.0028_graph_contract_7")
    assert migration.to_v7(payload(6)) == payload(7)
    assert migration.to_v6(payload(7)) == payload(6)
    assert migration.to_v7(payload(7)) is None
    assert migration.to_v6(payload(6)) is None


@pytest.mark.django_db(transaction=True)
def test_contract_7_migration_converts_stored_graphs():
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        old = migrate(BEFORE)
        dataset = old.get_model(APP, "GenreGraphDataset").objects.create(key="contract", payload=payload(6))
        revision = uuid4()
        old.get_model(APP, "GenreGraphRevision").objects.create(dataset=dataset, revision=revision, payload=payload(6))

        new = migrate(AFTER)
        assert new.get_model(APP, "GenreGraphDataset").objects.get(pk="contract").payload == payload(7)
        assert new.get_model(APP, "GenreGraphRevision").objects.get(revision=revision).payload == payload(7)

        old = migrate(BEFORE)
        assert old.get_model(APP, "GenreGraphDataset").objects.get(pk="contract").payload == payload(6)
        assert old.get_model(APP, "GenreGraphRevision").objects.get(revision=revision).payload == payload(6)
    finally:
        # Audit rows reject DELETE, which the transactional flush needs: empty them by unwinding the graph tables.
        MigrationExecutor(connection).recorder.record_unapplied(APP, "0024_restrict_regional_access")
        MigrationExecutor(connection).migrate([(APP, "0015_trackplaylistrel_playlist_genre_pos_idx")])
        MigrationExecutor(connection).migrate(latest)
