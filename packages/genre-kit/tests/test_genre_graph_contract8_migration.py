"""Migration 0032 drops overview types and derives overview umbrella flags from membership alone."""

import importlib
from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from the_music_tree_genre_graph import GenreGraph, GraphValidationError

APP = "the_music_tree_genre_kit"
BEFORE = (APP, "0031_trackplaylistrel_genre_track_idx")
AFTER = (APP, "0032_graph_contract_8")
EVIDENCE = {"decisionId": "migration", "source": "fixture", "rationale": "contract migration"}
REVERSE = {
    "decisionId": "migration:0032-reverse",
    "source": "the-music-tree-genre-kit",
    "rationale": "Contract 8 has no overview type; restored as historical",
}


def overview(key, umbrella, **legacy):
    return {"id": f"LOCAL:{key}", "name": key, "isOverview": True, "isUmbrella": umbrella, **legacy}


def genre(key):
    return {"id": f"LOCAL:{key}", "name": key, "isOverview": False}


def member(child, parent):
    return {
        "childId": f"LOCAL:{child}",
        "parentId": f"LOCAL:{parent}",
        "type": "classification",
        "provenance": EVIDENCE,
    }


# ``russia`` is ``current`` without members: umbrella in contract 7, not in contract 8.
# ``region`` is ``current`` with only an overview member; ``old`` is ``historical`` with a genre member.
V7 = {
    "contractVersion": 7,
    "curationExportedOn": "2026-11-14T00:00:00Z",
    "nodes": [
        overview("russia", True, overviewType="current", overviewProvenance=EVIDENCE),
        overview("region", True, overviewType="current", overviewProvenance=EVIDENCE),
        overview("old", True, overviewType="historical", overviewProvenance=EVIDENCE),
        genre("dub"),
    ],
    "relations": [member("russia", "region"), member("dub", "old")],
    "globalRoots": [],
}
V8 = {
    **V7,
    "contractVersion": 8,
    "nodes": [overview("russia", False), overview("region", True), overview("old", True), genre("dub")],
}


def restored(payload):
    """Reversing keeps the flags and restores every overview as historical: the original types are lost."""
    result = deepcopy(payload)
    result["contractVersion"] = 7
    for node in result["nodes"]:
        if node["isOverview"]:
            node.update(overviewType="historical", overviewProvenance=REVERSE)
    return result


def migrate(target):
    MigrationExecutor(connection).migrate([target])
    return MigrationExecutor(connection).loader.project_state(target).apps


def assert_revisions_immutable(revisions):
    """The rewrite lifts the immutability trigger: it must be back afterwards."""
    with pytest.raises(DatabaseError, match="immutable"), transaction.atomic():
        revisions.objects.update(payload={})


def test_conversions_drop_overview_type_and_derive_umbrellas():
    migration = importlib.import_module("the_music_tree_genre_kit.migrations.0032_graph_contract_8")
    assert migration.to_v8(V7) == V8
    assert migration.to_v8(V8) is None
    assert migration.to_v7(V7) is None
    assert migration.to_v7(V8) == restored(V8)
    assert migration.to_v8(restored(V8)) == V8
    with pytest.raises(GraphValidationError, match="Invalid graph contract"):
        GenreGraph(V8)


@pytest.mark.django_db(transaction=True)
def test_contract_8_migration_converts_stored_graphs():
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        old = migrate(BEFORE)
        revision = uuid4()
        dataset = old.get_model(APP, "GenreGraphDataset").objects.create(
            key="contract",
            revision=revision,
            contract_version=7,
            curation_exported_on=datetime(2026, 11, 14, tzinfo=UTC),
        )
        old.get_model(APP, "GenreGraphRevision").objects.create(dataset=dataset, revision=revision, payload=V7)
        archived = uuid4()  # an older revision no dataset points to, still restorable
        old.get_model(APP, "GenreGraphRevision").objects.create(dataset=dataset, revision=archived, payload=V7)
        nodes = old.get_model(APP, "GenreGraphNode")
        for node in V7["nodes"]:
            nodes.objects.create(
                dataset=dataset,
                identity=node["id"],
                is_umbrella=node.get("isUmbrella", False),
                is_overview=node["isOverview"],
                state="regional",
            )

        new = migrate(AFTER)
        revisions = new.get_model(APP, "GenreGraphRevision")
        assert revisions.objects.get(revision=revision).payload == V8
        assert revisions.objects.get(revision=archived).payload == V8
        assert_revisions_immutable(revisions)
        assert new.get_model(APP, "GenreGraphDataset").objects.get(pk="contract").contract_version == 8
        flags = dict(new.get_model(APP, "GenreGraphNode").objects.values_list("identity", "is_umbrella"))
        assert flags == {"LOCAL:russia": False, "LOCAL:region": True, "LOCAL:old": True, "LOCAL:dub": False}

        old = migrate(BEFORE)
        revisions = old.get_model(APP, "GenreGraphRevision")
        assert revisions.objects.get(revision=revision).payload == restored(V8)
        assert revisions.objects.get(revision=archived).payload == restored(V8)
        assert_revisions_immutable(revisions)
        assert old.get_model(APP, "GenreGraphDataset").objects.get(pk="contract").contract_version == 7
        flags = dict(old.get_model(APP, "GenreGraphNode").objects.values_list("identity", "is_umbrella"))
        assert flags == {"LOCAL:russia": False, "LOCAL:region": True, "LOCAL:old": True, "LOCAL:dub": False}
    finally:
        # Audit rows reject DELETE, which the transactional flush needs: empty them by unwinding the graph tables.
        MigrationExecutor(connection).recorder.record_unapplied(APP, "0024_restrict_regional_access")
        MigrationExecutor(connection).migrate([(APP, "0015_trackplaylistrel_playlist_genre_pos_idx")])
        MigrationExecutor(connection).migrate(latest)
