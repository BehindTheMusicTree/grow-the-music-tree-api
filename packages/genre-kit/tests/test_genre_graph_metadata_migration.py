"""Migration 0030 moves dataset metadata to columns and drops the dataset payload."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

APP = "the_music_tree_genre_kit"
BEFORE = (APP, "0029_graph_attribution_node_cover")
AFTER = (APP, "0030_graph_dataset_metadata")


def node(identity, flag):
    return {"id": identity, "isOverview": flag, **({"overviewType": "regional"} if flag else {})}


def payload(overviews):
    return {
        "contractVersion": 7,
        "curationExportedOn": "2026-11-14T00:00:00Z",
        "relations": [],
        "globalRoots": [],
        "nodes": [node(identity, flag) for identity, flag in overviews.items()],
    }


def migrate(target):
    MigrationExecutor(connection).migrate([target])
    return MigrationExecutor(connection).loader.project_state(target).apps


def unwind(latest):
    # Audit rows reject DELETE, which the transactional flush needs: empty them by unwinding the graph tables.
    MigrationExecutor(connection).recorder.record_unapplied(APP, "0024_restrict_regional_access")
    MigrationExecutor(connection).migrate([(APP, "0015_trackplaylistrel_playlist_genre_pos_idx")])
    MigrationExecutor(connection).migrate(latest)


def seed(old, current_matches=True):
    older, current = uuid4(), uuid4()
    old_payload = payload({"A": False, "GONE": True})
    new_payload = payload({"A": False, "B": True})
    dataset = old.get_model(APP, "GenreGraphDataset").objects.create(key="ref", revision=current, payload=new_payload)
    revisions = old.get_model(APP, "GenreGraphRevision")
    revisions.objects.create(dataset=dataset, revision=older, payload=old_payload)
    if current_matches:
        revisions.objects.create(dataset=dataset, revision=current, payload=new_payload)
    nodes = old.get_model(APP, "GenreGraphNode")
    for identity, active in (("A", True), ("B", True), ("GONE", False)):
        nodes.objects.create(dataset=dataset, identity=identity, is_active=active, is_umbrella=False, state="core")
    return new_payload


@pytest.mark.django_db(transaction=True)
def test_backfills_metadata_and_flags_then_restores_the_payload_on_reverse():
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        expected = seed(migrate(BEFORE))
        new = migrate(AFTER)
        dataset = new.get_model(APP, "GenreGraphDataset").objects.get(pk="ref")
        assert dataset.contract_version == 7
        assert dataset.curation_exported_on == datetime(2026, 11, 14, tzinfo=UTC)
        flags = dict(new.get_model(APP, "GenreGraphNode").objects.values_list("identity", "is_overview"))
        assert flags == {"A": False, "B": True, "GONE": True}
        old = migrate(BEFORE)
        assert old.get_model(APP, "GenreGraphDataset").objects.get(pk="ref").payload == expected
    finally:
        unwind(latest)


@pytest.mark.django_db(transaction=True)
def test_fails_fast_without_the_current_revision_archive():
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        seed(migrate(BEFORE), current_matches=False)
        with pytest.raises(RuntimeError, match="archive missing or different"):
            migrate(AFTER)
    finally:
        unwind(latest)
