import importlib
import json
import threading
import time
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from django.apps import apps as django_apps
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from the_music_tree_genre_graph import GenreGraph, GraphValidationError

from the_music_tree_genre_kit.genre_graph import publication, storage
from the_music_tree_genre_kit.genre_graph.assignments import assignment_snapshot, register_evidence
from the_music_tree_genre_kit.genre_graph.models import (
    GenreGraphAccess,
    GenreGraphAssignmentState,
    GenreGraphAttribution,
    GenreGraphAttributionEvidence,
    GenreGraphAttributionRevision,
    GenreGraphDataset,
    GenreGraphEvidence,
    GenreGraphNode,
    GenreGraphRevision,
    GraphScope,
)
from the_music_tree_genre_kit.genre_graph.publication import publish_staged_attributions
from the_music_tree_genre_kit.genre_graph.statistics import analyze_changed_tables
from the_music_tree_genre_kit.genre_graph.storage import (
    GRAPH_CONTRACT_VERSION,
    GraphRevisionConflict,
    current_payload,
    effective_attributions,
    graph_read_transaction,
    graph_write_transaction,
    merge_graph_nodes,
    replace_graph,
    replace_track_attributions,
    restore_graph,
    restore_track_attributions,
    select_tracks,
    selected_attributions,
    tracks_needing_refinement,
)
from the_music_tree_genre_kit.track.Track import Track

pytestmark = pytest.mark.django_db


@pytest.fixture
def payload():
    return json.loads((Path(__file__).parent / "fixtures/genre_graph/regional-v2.json").read_text())


@pytest.fixture
def dataset(payload):
    return replace_graph(key="reference", payload=payload, expected_revision=None)


def ref(name):
    return f"LOCAL:{name}"


def provenance(name):
    return {"decisionId": name, "source": "synthetic fixture", "rationale": "Controlled explicit attribution"}


def assignment_revision(dataset, song):
    return (
        GenreGraphAssignmentState.objects.filter(dataset=dataset, track=song).values_list("revision", flat=True).first()
    )


def assign(dataset, track, *identities):
    replace_track_attributions(
        key=dataset.key,
        track_id=track.pk,
        attributions={ref(identity): [provenance(identity)] for identity in identities},
        expected_revision=dataset.revision,
        expected_assignment_revision=assignment_revision(dataset, track),
    )


def tracks(*names):
    instances = [Track(title=name) for name in names]
    Track.objects.bulk_create(instances)
    return instances


def node_of(key, identity):
    return GenreGraphNode.objects.get(dataset_id=key, identity=ref(identity))


def selected(identity, scope="extended"):
    return set(
        select_tracks(Track.objects.all(), node=node_of("reference", identity), scope=scope).values_list(
            "title", flat=True
        )
    )


def test_e03_idempotent_import_preserves_node_keys_and_assignments(dataset, payload):
    original = dict(dataset.nodes.values_list("identity", "pk"))
    (song,) = tracks("French dub")
    assign(dataset, song, "french-dub")
    repeated = replace_graph(key=dataset.key, payload=payload, expected_revision=dataset.revision)
    assert repeated.revision == dataset.revision
    assert dict(repeated.nodes.values_list("identity", "pk")) == original
    assert GenreGraphRevision.objects.count() == 1
    assert selected("dub") == {"French dub"}


def test_e03_bulk_write_context_rejects_stale_graph_revision(dataset, payload):
    changed = deepcopy(payload)
    changed["nodes"][0]["name"] = "Renamed"
    replace_graph(key=dataset.key, payload=changed, expected_revision=dataset.revision)
    with (
        pytest.raises(GraphRevisionConflict, match="reload before writing"),
        graph_write_transaction(key=dataset.key, expected_revision=dataset.revision),
    ):
        pytest.fail("A stale bulk writer must fail before mutation")


def test_m01_m03_e09_sql_exact_sets_distinct_counts_and_unclassified_tracks(dataset):
    jamaican, french, british, unknown_region, unclassified = tracks(
        "Jamaican", "French", "British", "Unknown region", "No genre"
    )
    assign(dataset, jamaican, "jamaican-dub")
    assign(dataset, french, "french-dub")
    assign(dataset, british, "british-dub")
    assign(dataset, unknown_region, "dub")
    assert selected("dub", "restricted") == {"Unknown region"}
    assert selected("dub") == {"Jamaican", "French", "British", "Unknown region"}
    assert selected("france") == {"French"}
    assert selected("jamaica") == {"Jamaican"}
    assert selected("britain") == {"British"}
    assert selected("world") == {"Jamaican", "French", "British"}
    assert select_tracks(Track.objects.all(), node=node_of(dataset.key, "world")).count() == 3
    assert set(Track.objects.values_list("pk", flat=True)) == {
        jamaican.pk,
        french.pk,
        british.pk,
        unknown_region.pk,
        unclassified.pk,
    }


def test_r06_r07_effective_attributions_are_active_and_umbrellas_need_refinement(dataset):
    inherited, independent, direct = tracks("Inherited", "Independent", "Direct")
    assign(dataset, inherited, "breton-rock")
    assign(dataset, independent, "jamaica")
    assign(dataset, direct, "brittany")
    effective = effective_attributions(key=dataset.key)
    assert set(effective.filter(track=inherited).values_list("node__identity", flat=True)) == {ref("breton-rock")}
    assert set(tracks_needing_refinement(Track.objects.all(), key=dataset.key).values_list("title", flat=True)) == {
        "Independent",
        "Direct",
    }
    assert selected("france") == {"Inherited", "Direct"}


def test_e02_invalid_import_leaves_dataset_and_assignments_usable(dataset, payload):
    before = list(GenreGraphAccess.objects.values_list("ancestor_id", "descendant_id"))
    payload["relations"][0]["parentId"] = "LOCAL:missing"
    with pytest.raises(GraphValidationError, match="Missing"):
        replace_graph(key=dataset.key, payload=payload, expected_revision=dataset.revision)
    dataset.refresh_from_db()
    assert list(GenreGraphAccess.objects.values_list("ancestor_id", "descendant_id")) == before
    assert GenreGraph(current_payload(dataset)).node_ids
    assert GenreGraphRevision.objects.count() == 1


def test_e03_e04_removing_relation_replaces_closure_and_restore_retains_identity(dataset, payload):
    (song,) = tracks("French")
    assign(dataset, song, "french-dub")
    original = dict(dataset.nodes.values_list("identity", "pk"))
    changed = deepcopy(payload)
    for edge in changed["relations"]:
        if edge["childId"] == ref("french-dub") and edge["parentId"] == ref("france"):
            edge["parentId"] = ref("britain")
    for node in changed["nodes"]:
        if node["id"] == ref("french-dub"):
            node.pop("displayParentId", None)
    updated = replace_graph(key=dataset.key, payload=changed, expected_revision=dataset.revision)
    assert updated.revision != dataset.revision
    assert selected("france") == set()
    assert selected("dub") == {"French"}
    restored = restore_graph(key=dataset.key, revision=dataset.revision, expected_revision=updated.revision)
    assert selected("france") == {"French"}
    assert dict(restored.nodes.values_list("identity", "pk")) == original
    assert GenreGraphRevision.objects.count() == 3


def test_e02_e03_removed_attributed_identity_requires_explicit_mapping(dataset, payload):
    (song,) = tracks("French")
    assign(dataset, song, "french-dub")
    payload["nodes"] = [node for node in payload["nodes"] if node["id"] != ref("french-dub")]
    payload["relations"] = [edge for edge in payload["relations"] if edge["childId"] != ref("french-dub")]
    with pytest.raises(GraphValidationError, match="Retirements"):
        replace_graph(key=dataset.key, payload=payload, expected_revision=dataset.revision)
    dataset.refresh_from_db()
    assert selected("france") == {"French"}
    assert GenreGraphRevision.objects.count() == 1


def test_e03_e04_outer_transaction_rollback_restores_graph_and_assignments(dataset, payload):
    (song,) = tracks("French")
    assign(dataset, song, "french-dub")
    original_revision = dataset.revision

    def abort_import():
        with transaction.atomic():
            payload["nodes"][0]["name"] = "Changed"
            updated = replace_graph(key=dataset.key, payload=payload, expected_revision=dataset.revision)
            assign(updated, song, "jamaican-dub")
            assert selected("jamaica") == {"French"}
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        abort_import()
    dataset.refresh_from_db()
    assert dataset.revision == original_revision
    assert selected("france") == {"French"}
    assert selected("jamaica") == set()


def test_e02_revision_conflicts_never_overwrite(dataset, payload):
    with pytest.raises(GraphRevisionConflict):
        replace_graph(key=dataset.key, payload=payload, expected_revision=None)
    with pytest.raises(GraphRevisionConflict):
        replace_graph(key="missing", payload=payload, expected_revision=dataset.revision)
    (song,) = tracks("French")
    payload["nodes"][0]["name"] = "Changed"
    replace_graph(key=dataset.key, payload=payload, expected_revision=dataset.revision)
    with pytest.raises(GraphRevisionConflict):
        assign(dataset, song, "french-dub")
    assert not GenreGraphAttribution.objects.exists()


def test_e02_empty_attribution_is_explicit_and_bad_provenance_rolls_back(dataset):
    (song,) = tracks("French")
    assign(dataset, song, "french-dub")
    with pytest.raises(GraphValidationError, match=r"[Ee]vidence"):
        replace_track_attributions(
            key=dataset.key,
            track_id=song.pk,
            attributions={ref("dub"): [{}]},
            expected_revision=dataset.revision,
            expected_assignment_revision=assignment_revision(dataset, song),
        )
    assert selected("france") == {"French"}
    assign(dataset, song)
    assert not GenreGraphAttribution.objects.exists()
    assert Track.objects.filter(pk=song.pk).exists()


def test_e02_inactive_node_selects_nothing(dataset):
    (song,) = tracks("Dub")
    assign(dataset, song, "dub")
    node = node_of(dataset.key, "dub")
    node.is_active = False
    assert not select_tracks(Track.objects.all(), node=node).exists()
    assert not select_tracks(Track.objects.all(), node=node, include_descendants=False).exists()


def test_e02_invalid_scope_is_rejected(dataset):
    with pytest.raises(GraphValidationError, match="Invalid selection scope"):
        select_tracks(Track.objects.all(), node=node_of(dataset.key, "dub"), scope="bogus")


def test_e02_scope_accepts_enum_and_string(dataset):
    (song,) = tracks("Dub")
    assign(dataset, song, "dub")
    node = node_of(dataset.key, "dub")
    for scope in (GraphScope.RESTRICTED, "restricted"):
        assert list(select_tracks(Track.objects.all(), node=node, scope=scope)) == [song]


def test_e02_select_tracks_is_lazy(dataset, django_assert_num_queries):
    node = node_of(dataset.key, "dub")
    with django_assert_num_queries(0):
        queryset = select_tracks(Track.objects.all(), node=node)
    with django_assert_num_queries(1):
        list(queryset)


def test_e04_membership_revision_changes_only_for_committed_changes(dataset, payload):
    (song,) = tracks("French")
    original = dataset.membership_revision
    assign(dataset, song, "french-dub")
    dataset.refresh_from_db()
    assigned = dataset.membership_revision
    assert assigned != original
    assign(dataset, song, "french-dub")
    dataset.refresh_from_db()
    assert dataset.membership_revision == assigned

    def abort_assignment():
        with transaction.atomic():
            assign(dataset, song, "jamaican-dub")
            raise RuntimeError("rollback")

    with pytest.raises(RuntimeError):
        abort_assignment()
    dataset.refresh_from_db()
    assert dataset.membership_revision == assigned
    payload["nodes"][0]["name"] = "Renamed"
    updated = replace_graph(key=dataset.key, payload=payload, expected_revision=dataset.revision)
    assert updated.membership_revision != assigned


@pytest.mark.parametrize(
    "bad", [None, [], "source", {"decisionId": "x"}, {"decisionId": " ", "source": "x", "rationale": "x"}]
)
def test_e02_invalid_provenance_preserves_attributions_and_revision(dataset, bad):
    (song,) = tracks("French")
    assign(dataset, song, "french-dub")
    dataset.refresh_from_db()
    revision = dataset.membership_revision
    with pytest.raises(GraphValidationError, match=r"[Ee]vidence"):
        replace_track_attributions(
            key=dataset.key,
            track_id=song.pk,
            attributions={ref("dub"): [bad]},
            expected_revision=dataset.revision,
            expected_assignment_revision=assignment_revision(dataset, song),
        )
    dataset.refresh_from_db()
    assert dataset.membership_revision == revision
    assert selected("france") == {"French"}


def test_e02_personal_tracks_cannot_enter_reference_graph(dataset, django_user_model):
    user = django_user_model.objects.create(username="personal")
    song = Track(title="Private", user=user)
    Track.objects.bulk_create([song])
    with pytest.raises(GraphValidationError, match="ownerless"):
        assign(dataset, song, "dub")
    assert not GenreGraphAttribution.objects.exists()


def test_e02_unknown_attribution_rejected_without_graph_revalidation(dataset, monkeypatch):
    (song,) = tracks("French")

    def unexpected_validation(*args, **kwargs):
        pytest.fail("An attribution must not revalidate the full graph")

    monkeypatch.setattr("the_music_tree_genre_kit.genre_graph.storage.GenreGraph", unexpected_validation)
    assign(dataset, song, "french-dub")
    with pytest.raises(GraphValidationError, match="Unknown attribution"):
        assign(dataset, song, "missing")
    assert selected("france") == {"French"}


def test_e07_sql_scopes_and_direct_coverage(dataset):
    parent, expression, exited = tracks("Parent", "Expression", "Exited")
    assign(dataset, parent, "reggae")
    assign(dataset, expression, "french-dub")
    assign(dataset, exited, "french-reggae-fusion")
    assert selected("reggae", "restricted") == {"Parent"}
    assert selected("reggae", "expressions") == {"Expression", "Exited"}
    assert selected("reggae", "extended") == {"Parent", "Expression", "Exited"}
    assert set(select_tracks(Track.objects.all(), node=node_of(dataset.key, "reggae"), include_descendants=False)) == {
        parent
    }
    with pytest.raises(GraphValidationError, match="Invalid selection scope"):
        selected("france", "canonical")


@pytest.mark.parametrize("mutation", ["bulk_create", "update", "bulk_update", "delete", "track_delete"])
def test_e04_database_invalidation_covers_bulk_writes_and_cascades(dataset, mutation):
    (song,) = tracks("French")
    node = dataset.nodes.get(identity=ref("french-dub"))
    if mutation != "bulk_create":
        assign(dataset, song, "french-dub")
    dataset.refresh_from_db()
    before = dataset.membership_revision
    track_pk = song.pk

    def change():
        match mutation:
            case "bulk_create":
                GenreGraphAttribution.objects.bulk_create(
                    [
                        GenreGraphAttribution(
                            track=song,
                            node=node,
                            dataset=dataset,
                        )
                    ]
                )
            case "update":
                GenreGraphAttribution.objects.get(track=song).evidence.add(
                    GenreGraphEvidence.objects.create(
                        dataset=dataset, decision_id="updated", source="fixture", rationale="test"
                    )
                )
            case "bulk_update":
                attribution = GenreGraphAttribution.objects.get(track=song)
                attribution.node = dataset.nodes.get(identity=ref("jamaican-dub"))
                GenreGraphAttribution.objects.bulk_update([attribution], ["node"])
            case "delete":
                GenreGraphAttribution.objects.filter(track=song).delete()
            case "track_delete":
                Track.objects.filter(pk=track_pk).delete()

    def abort_change():
        with transaction.atomic():
            change()
            dataset.refresh_from_db()
            assert dataset.membership_revision != before
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        abort_change()
    dataset.refresh_from_db()
    assert dataset.membership_revision == before
    change()
    dataset.refresh_from_db()
    assert dataset.membership_revision != before


def test_e03_assignment_history_restores_provenance_and_rolls_back_with_mutations(dataset):
    (song,) = tracks("French")
    assign(dataset, song, "french-dub")
    archived = GenreGraphAttributionRevision.objects.get(attributions={ref("french-dub"): [provenance("french-dub")]})
    initial = GenreGraphAttributionRevision.objects.count()

    def abort_change():
        with transaction.atomic():
            assign(dataset, song, "jamaican-dub")
            assert GenreGraphAttributionRevision.objects.count() > initial
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        abort_change()
    assert GenreGraphAttributionRevision.objects.count() == initial
    assign(dataset, song, "jamaican-dub")
    assert selected("jamaica") == {"French"}
    restore_track_attributions(
        key=dataset.key,
        track_id=song.pk,
        revision=archived.revision,
        expected_revision=dataset.revision,
        expected_assignment_revision=assignment_revision(dataset, song),
    )
    assert selected("france") == {"French"}
    assert selected("jamaica") == set()
    assert assignment_snapshot(dataset=dataset, track_id=song.pk) == archived.attributions


def test_e03_assignment_restore_rejects_missing_identity_atomically(dataset, payload):
    (song,) = tracks("French")
    assign(dataset, song, "french-dub")
    archived = GenreGraphAttributionRevision.objects.get(attributions={ref("french-dub"): [provenance("french-dub")]})
    assign(dataset, song, "dub")
    payload["nodes"] = [node for node in payload["nodes"] if node["id"] != ref("french-dub")]
    payload["relations"] = [edge for edge in payload["relations"] if edge["childId"] != ref("french-dub")]
    updated = replace_graph(
        key=dataset.key,
        payload=payload,
        expected_revision=dataset.revision,
        retirements={ref("french-dub"): {"target": None, "provenance": provenance("retire-french-dub")}},
    )
    before = GenreGraphAttributionRevision.objects.count()
    with pytest.raises(GraphValidationError, match="Unknown attribution"):
        restore_track_attributions(
            key=dataset.key,
            track_id=song.pk,
            revision=archived.revision,
            expected_revision=updated.revision,
            expected_assignment_revision=assignment_revision(dataset, song),
        )
    assert GenreGraphAttributionRevision.objects.count() == before
    assert selected("dub") == {"French"}


@pytest.mark.parametrize("operation", ["create", "transfer"])
def test_e02_database_rejects_private_track_attributions(dataset, django_user_model, operation):
    user = django_user_model.objects.create(username="personal")
    (song,) = tracks("Reference")
    node = dataset.nodes.get(identity=ref("dub"))
    if operation == "create":
        Track.objects.filter(pk=song.pk).update(user=user)
    else:
        assign(dataset, song, "dub")

    def invalid_change():
        with transaction.atomic():
            if operation == "create":
                GenreGraphAttribution.objects.bulk_create(
                    [
                        GenreGraphAttribution(
                            track=song,
                            node=node,
                            dataset=dataset,
                        )
                    ]
                )
            else:
                Track.objects.filter(pk=song.pk).update(user=user)

    with pytest.raises(IntegrityError, match="ownerless"):
        invalid_change()
    assert GenreGraphAttribution.objects.filter(track=song).exists() == (operation == "transfer")


def test_retirement_and_reactivation_reuse_permanent_node(dataset, payload):
    original = dataset.nodes.get(identity=ref("french-dub"))
    changed = deepcopy(payload)
    changed["nodes"] = [n for n in changed["nodes"] if n["id"] != original.identity]
    changed["relations"] = [r for r in changed["relations"] if r["childId"] != original.identity]
    decisions = {original.identity: {"target": None, "provenance": provenance("retire")}}
    updated = replace_graph(key=dataset.key, payload=changed, expected_revision=dataset.revision, retirements=decisions)
    original.refresh_from_db()
    assert not original.is_active
    assert GenreGraphRevision.objects.get(revision=updated.revision).retirements == decisions
    assert not GenreGraphAccess.objects.filter(ancestor=original).exists()
    restored = restore_graph(key=dataset.key, revision=dataset.revision, expected_revision=updated.revision)
    assert restored.nodes.get(identity=original.identity, is_active=True).pk == original.pk


def test_metadata_change_does_not_rewrite_closure_rows(dataset, payload):
    original = set(GenreGraphAccess.objects.values_list("pk", flat=True))
    payload["nodes"][0]["name"] = "Changed label"
    replace_graph(key=dataset.key, payload=payload, expected_revision=dataset.revision)
    assert set(GenreGraphAccess.objects.values_list("pk", flat=True)) == original


def test_access_scope_migration_removes_only_invalid_rows_and_invalidates_membership(dataset, payload):
    other = replace_graph(key="other", payload=payload, expected_revision=None)
    ancestor = node_of("reference", "france")
    descendant = node_of("reference", "dub")
    assert not GenreGraphAccess.objects.filter(ancestor=ancestor, descendant=descendant, scope="extended").exists()
    GenreGraphAccess.objects.create(dataset=dataset, ancestor=ancestor, descendant=descendant, scope="restricted")
    previous = dataset.membership_revision
    other_revision = other.membership_revision
    before = GenreGraphAccess.objects.count()
    migration = importlib.import_module("the_music_tree_genre_kit.migrations.0024_restrict_regional_access")
    migration.restrict_access(django_apps, SimpleNamespace(connection=connection))
    dataset.refresh_from_db()
    other.refresh_from_db()
    assert GenreGraphAccess.objects.count() == before - 1
    assert dataset.membership_revision != previous
    assert other.membership_revision == other_revision
    assert (
        replace_graph(key=dataset.key, payload=payload, expected_revision=dataset.revision).revision == dataset.revision
    )


@pytest.mark.parametrize("endpoint", ["ancestor", "descendant"])
def test_database_rejects_cross_dataset_access(dataset, payload, endpoint):
    other = replace_graph(key="other", payload=payload, expected_revision=None)
    node = dataset.nodes.first()
    kwargs = {"dataset": dataset, "ancestor": node, "descendant": node, "scope": "extended"}
    kwargs[endpoint] = other.nodes.first()
    with pytest.raises(IntegrityError), transaction.atomic():
        GenreGraphAccess.objects.create(**kwargs)


@pytest.mark.parametrize("field", ["identity", "dataset_id"])
def test_database_rejects_node_identity_mutation(dataset, payload, field):
    other = replace_graph(key="other", payload=payload, expected_revision=None)
    node = dataset.nodes.first()
    value = "LOCAL:stolen" if field == "identity" else other.pk
    with pytest.raises(IntegrityError), transaction.atomic():
        dataset.nodes.filter(pk=node.pk).update(**{field: value})


def without_nodes(payload, *identities):
    changed = deepcopy(payload)
    removed = {ref(identity) for identity in identities}
    changed["nodes"] = [node for node in changed["nodes"] if node["id"] not in removed]
    changed["relations"] = [
        edge for edge in changed["relations"] if edge["childId"] not in removed and edge["parentId"] not in removed
    ]
    return changed


def test_retirement_merges_all_evidence_and_archives_complete_assignment_sets(dataset, payload):
    song, other = tracks("Shared dub", "Other dub")
    assign(dataset, song, "french-dub")
    assign(dataset, other, "jamaican-dub")
    before = assignment_snapshot(dataset=dataset, track_id=song.pk)
    reviewed = assignment_revision(dataset, song)
    updated = replace_graph(
        key=dataset.key,
        payload=without_nodes(payload, "french-dub", "jamaican-dub"),
        expected_revision=dataset.revision,
        retirements={
            ref(identity): {"target": ref("dub"), "provenance": provenance("retire-" + identity)}
            for identity in ("french-dub", "jamaican-dub")
        },
    )
    after = assignment_snapshot(dataset=updated, track_id=song.pk)
    assert set(after) == {ref("dub")}
    assert {value["decisionId"] for value in after[ref("dub")]} == {"french-dub", "retire-french-dub"}
    assert {value["decisionId"] for value in assignment_snapshot(dataset=updated, track_id=other.pk)[ref("dub")]} == {
        "jamaican-dub",
        "retire-jamaican-dub",
    }
    assert GenreGraphAttributionRevision.objects.get(revision=reviewed).attributions == before
    current = assignment_revision(updated, song)
    assert current != reviewed
    assert GenreGraphAttributionRevision.objects.get(revision=current).attributions == after
    with pytest.raises(GraphRevisionConflict, match="assignments changed"):
        replace_track_attributions(
            key=dataset.key,
            track_id=song.pk,
            attributions={},
            expected_revision=updated.revision,
            expected_assignment_revision=reviewed,
        )


def test_mixed_retirement_keeps_existing_evidence_links_without_duplicates(dataset, payload):
    moved, cleared = tracks("Moved", "Cleared")
    assign(dataset, moved, "french-dub")
    assign(dataset, cleared, "jamaican-dub")
    decision = provenance("french-dub")
    old_link = GenreGraphAttributionEvidence.objects.get(attribution__track=moved).pk
    updated = replace_graph(
        key=dataset.pk,
        payload=without_nodes(payload, "french-dub", "jamaican-dub"),
        expected_revision=dataset.revision,
        retirements={
            ref("french-dub"): {"target": ref("dub"), "provenance": decision},
            ref("jamaican-dub"): {"target": None, "provenance": provenance("clear")},
        },
    )
    assert assignment_snapshot(dataset=updated, track_id=moved.pk) == {ref("dub"): [decision]}
    assert GenreGraphAttributionEvidence.objects.get(attribution__track=moved).pk == old_link
    assert assignment_snapshot(dataset=updated, track_id=cleared.pk) == {}
    assert GenreGraphAttributionRevision.objects.get(revision=assignment_revision(updated, cleared)).attributions == {}


def test_null_retirement_archives_original_and_keeps_decision(dataset, payload):
    (song,) = tracks("French")
    assign(dataset, song, "french-dub")
    reviewed = assignment_revision(dataset, song)
    decision = {"target": None, "provenance": provenance("explicit-clear")}
    updated = replace_graph(
        key=dataset.key,
        payload=without_nodes(payload, "french-dub"),
        expected_revision=dataset.revision,
        retirements={ref("french-dub"): decision},
    )
    assert assignment_snapshot(dataset=updated, track_id=song.pk) == {}
    assert GenreGraphAttributionRevision.objects.get(revision=reviewed).attributions == {
        ref("french-dub"): [provenance("french-dub")]
    }
    assert GenreGraphRevision.objects.get(revision=updated.revision).retirements[ref("french-dub")] == decision
    assert GenreGraphAttributionRevision.objects.get(revision=assignment_revision(updated, song)).attributions == {}


def test_assignment_cas_covers_empty_sets_and_sql_evidence_mutations(dataset):
    (song,) = tracks("French")
    assign(dataset, song, "dub")
    reviewed = assignment_revision(dataset, song)
    row = GenreGraphAttribution.objects.get(track=song)
    extra = GenreGraphEvidence.objects.create(dataset=dataset, decision_id="extra", source="test", rationale="test")
    GenreGraphAttributionEvidence.objects.create(attribution=row, evidence=extra)
    assert assignment_revision(dataset, song) != reviewed
    with pytest.raises(GraphRevisionConflict, match="assignments changed"):
        replace_track_attributions(
            key=dataset.key,
            track_id=song.pk,
            attributions={},
            expected_revision=dataset.revision,
            expected_assignment_revision=reviewed,
        )
    assign(dataset, song)
    reviewed = assignment_revision(dataset, song)
    with pytest.raises(GraphRevisionConflict, match="assignments changed"):
        replace_track_attributions(
            key=dataset.key,
            track_id=song.pk,
            attributions={},
            expected_revision=dataset.revision,
            expected_assignment_revision=None,
        )
    assert assignment_revision(dataset, song) == reviewed


def test_conflicting_decision_content_rolls_back_graph_retirement(dataset, payload):
    (song,) = tracks("French")
    assign(dataset, song, "french-dub")
    before = assignment_snapshot(dataset=dataset, track_id=song.pk)
    with pytest.raises(GraphValidationError, match="Conflicting evidence"):
        replace_graph(
            key=dataset.key,
            payload=without_nodes(payload, "french-dub"),
            expected_revision=dataset.revision,
            retirements={
                ref("french-dub"): {
                    "target": ref("dub"),
                    "provenance": {**provenance("french-dub"), "rationale": "different"},
                }
            },
        )
    assert GenreGraphDataset.objects.get(pk=dataset.key).revision == dataset.revision
    assert assignment_snapshot(dataset=dataset, track_id=song.pk) == before


@pytest.mark.parametrize(
    "model,field,value",
    [
        (GenreGraphEvidence, "rationale", "rewritten"),
        (GenreGraphRevision, "retirements", {}),
        (GenreGraphAttributionRevision, "attributions", {}),
    ],
)
def test_database_rejects_evidence_and_audit_updates(dataset, model, field, value):
    (song,) = tracks("French")
    assign(dataset, song, "dub")
    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic():
        model.objects.all().update(**{field: value})


def test_retired_nodes_reject_direct_sql_attribution(dataset, payload):
    (song,) = tracks("French")
    node = dataset.nodes.get(identity=ref("french-dub"))
    replace_graph(
        key=dataset.key,
        payload=without_nodes(payload, "french-dub"),
        expected_revision=dataset.revision,
        retirements={ref("french-dub"): {"target": None, "provenance": provenance("retire")}},
    )
    with pytest.raises(IntegrityError, match="active graph"), transaction.atomic():
        GenreGraphAttribution.objects.create(track=song, node=node)


def test_restore_never_recreates_deleted_track(dataset):
    (song,) = tracks("Deleted")
    assign(dataset, song, "dub")
    reviewed = assignment_revision(dataset, song)
    track_id = song.pk
    Track.objects.filter(pk=track_id).delete()
    with pytest.raises(Track.DoesNotExist):
        restore_track_attributions(
            key=dataset.key,
            track_id=track_id,
            revision=reviewed,
            expected_revision=dataset.revision,
            expected_assignment_revision=None,
        )
    assert not Track.objects.filter(pk=track_id).exists()


def test_retirement_failure_after_remap_restores_complete_database_state(dataset, payload, monkeypatch):
    (song,) = tracks("Shared dub")
    assign(dataset, song, "french-dub")
    models = (
        GenreGraphDataset,
        type(dataset.nodes.first()),
        GenreGraphAccess,
        GenreGraphAttribution,
        GenreGraphAttributionEvidence,
        GenreGraphEvidence,
        GenreGraphAssignmentState,
        GenreGraphRevision,
        GenreGraphAttributionRevision,
    )

    def snapshot():
        return {model: list(model.objects.order_by("pk").values()) for model in models}

    before = snapshot()

    def fail_after_remap(*args):
        assert assignment_snapshot(dataset=dataset, track_id=song.pk) != {ref("french-dub"): [provenance("french-dub")]}
        raise RuntimeError("publication failed after retirement")

    monkeypatch.setattr(storage, "replace_access", fail_after_remap)
    with pytest.raises(RuntimeError, match="after retirement"):
        replace_graph(
            key=dataset.key,
            payload=without_nodes(payload, "french-dub"),
            expected_revision=dataset.revision,
            retirements={ref("french-dub"): {"target": ref("dub"), "provenance": provenance("retire")}},
        )
    assert snapshot() == before


@pytest.mark.parametrize("mutation", ["link_insert", "link_update", "assignment_move"])
def test_database_rejects_cross_dataset_evidence(dataset, payload, mutation):
    other = replace_graph(key="other", payload=payload, expected_revision=None)
    (song,) = tracks("Dub")
    assign(dataset, song, "dub")
    assign(other, song, "dub")
    row = GenreGraphAttribution.objects.get(track=song, node__dataset=dataset)
    other_row = GenreGraphAttribution.objects.get(track=song, node__dataset=other)
    other_evidence = other_row.evidence.get()
    reviewed = assignment_revision(dataset, song)

    def corrupt():
        if mutation == "link_insert":
            GenreGraphAttributionEvidence.objects.create(attribution=row, evidence=other_evidence)
        elif mutation == "link_update":
            GenreGraphAttributionEvidence.objects.filter(attribution=row).update(evidence=other_evidence)
        else:
            other_row.delete()
            GenreGraphAttribution.objects.filter(pk=row.pk).update(node=other_row.node)

    with pytest.raises(IntegrityError, match="dataset"), transaction.atomic():
        corrupt()
    assert assignment_revision(dataset, song) == reviewed
    assert row.evidence.get().dataset_id == dataset.pk


@pytest.mark.parametrize("model", [GenreGraphEvidence, GenreGraphRevision, GenreGraphAttributionRevision])
def test_database_rejects_direct_sql_evidence_and_audit_deletion(dataset, model):
    (song,) = tracks("Dub")
    assign(dataset, song, "dub")
    before = model.objects.count()
    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"DELETE FROM {connection.ops.quote_name(model._meta.db_table)}")
    assert model.objects.count() == before


@pytest.mark.parametrize("failure", [None, "node", "evidence", "population", "after_archive"])
def test_staged_publication_preserves_complete_sets_empty_tokens_and_reviewed_retries(dataset, monkeypatch, failure):
    first, empty, untouched = tracks("Changed", "Cleared", "Untouched")
    for song in (first, empty, untouched):
        assign(dataset, song, "reggae")
    untouched_revision = assignment_revision(dataset, untouched)
    previous = assignment_revision(dataset, first)
    cleared = assignment_revision(dataset, empty)
    expected = {ref("dub"): [provenance("one"), provenance("two"), provenance("zero")]}
    with graph_write_transaction(key=dataset.pk, expected_revision=dataset.revision) as locked:
        evidence = register_evidence(locked, expected[ref("dub")])
        population = "population_" + uuid4().hex
        desired = "desired_" + uuid4().hex
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE TEMPORARY TABLE {quote(population)} (track_id uuid PRIMARY KEY)")
            cursor.execute(
                f"CREATE TEMPORARY TABLE {quote(desired)} (track_id uuid, node_id bigint, evidence_id bigint)"
            )
            prepared = [Track._meta.pk.get_db_prep_value(song.pk, connection) for song in (first, empty)]
            cursor.executemany(f"INSERT INTO {quote(population)} VALUES (%s)", [(pk,) for pk in prepared])
            cursor.executemany(
                f"INSERT INTO {quote(desired)} VALUES (%s, %s, %s)",
                [
                    (prepared[0], locked.nodes.get(identity=ref("dub")).pk, row.pk)
                    for row in reversed(evidence.values())
                ],
            )
            if failure:
                models = (
                    GenreGraphAttribution,
                    GenreGraphAttributionEvidence,
                    GenreGraphAssignmentState,
                    GenreGraphAttributionRevision,
                    GenreGraphDataset,
                )
                before = {model: list(model.objects.order_by("pk").values()) for model in models}
                if failure == "after_archive":
                    archive = publication.archive_population
                    archive_calls = 0

                    def fail_after_archive(*args, **kwargs):
                        nonlocal archive_calls
                        archive(*args, **kwargs)
                        archive_calls += 1
                        if archive_calls == 2:
                            raise RuntimeError("Interrupted publication")

                    monkeypatch.setattr(publication, "archive_population", fail_after_archive)
                elif failure == "population":
                    cursor.execute(f"DELETE FROM {quote(population)} WHERE track_id = %s", [prepared[0]])
                else:
                    cursor.execute(f"UPDATE {quote(desired)} SET {failure}_id = -1")
                error = RuntimeError if failure == "after_archive" else GraphValidationError
                with pytest.raises(error), transaction.atomic():
                    publish_staged_attributions(dataset=locked, population=population, assignments=desired)
                assert {model: list(model.objects.order_by("pk").values()) for model in models} == before
                cursor.execute(f"DROP TABLE {quote(desired)}")
                cursor.execute(f"DROP TABLE {quote(population)}")
                return
            publish_staged_attributions(dataset=locked, population=population, assignments=desired)
            first_token, empty_token = assignment_revision(locked, first), assignment_revision(locked, empty)
            assert first_token != previous
            assert empty_token != cleared
            assert assignment_snapshot(dataset=locked, track_id=first.pk) == expected
            assert assignment_snapshot(dataset=locked, track_id=empty.pk) == {}
            assert assignment_revision(locked, untouched) == untouched_revision
            assert GenreGraphAttributionRevision.objects.get(revision=previous).attributions == {
                ref("reggae"): [provenance("reggae")]
            }
            assert GenreGraphAttributionRevision.objects.get(revision=first_token).attributions == expected
            assert GenreGraphAttributionRevision.objects.get(revision=empty_token).attributions == {}
            membership = GenreGraphDataset.objects.get(pk=locked.pk).membership_revision
            publish_staged_attributions(dataset=locked, population=population, assignments=desired)
            assert assignment_revision(locked, first) == first_token
            assert assignment_revision(locked, empty) == empty_token
            assert GenreGraphDataset.objects.get(pk=locked.pk).membership_revision == membership
            cursor.execute(f"DROP TABLE {quote(desired)}")
            cursor.execute(f"DROP TABLE {quote(population)}")


def _publish_staged(locked, rows, population_tracks, **options):
    """Publish `rows` ((track, identity, evidence) tuples) for `population_tracks` through temporary staging tables."""
    population, desired = "population_" + uuid4().hex, "desired_" + uuid4().hex
    quote = connection.ops.quote_name
    prep = Track._meta.pk.get_db_prep_value
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE TEMPORARY TABLE {quote(population)} (track_id uuid PRIMARY KEY)")
        cursor.execute(f"CREATE TEMPORARY TABLE {quote(desired)} (track_id uuid, node_id bigint, evidence_id bigint)")
        cursor.executemany(
            f"INSERT INTO {quote(population)} VALUES (%s)", [(prep(song.pk, connection),) for song in population_tracks]
        )
        cursor.executemany(
            f"INSERT INTO {quote(desired)} VALUES (%s, %s, %s)",
            [(prep(song.pk, connection), locked.nodes.get(identity=ref(name)).pk, ev.pk) for song, name, ev in rows],
        )
        try:
            publish_staged_attributions(dataset=locked, population=population, assignments=desired, **options)
        finally:
            cursor.execute(f"DROP TABLE {quote(desired)}")
            cursor.execute(f"DROP TABLE {quote(population)}")


def _first_publication(dataset, chunk_size, steps=None):
    new, bare, same, changed = tracks("New", "Bare", "Same", "Changed")
    assign(dataset, same, "dub")
    assign(dataset, changed, "reggae")
    same_token, changed_token = assignment_revision(dataset, same), assignment_revision(dataset, changed)
    same_history = GenreGraphAttributionRevision.objects.filter(track_id=same.pk).count()
    with graph_write_transaction(key=dataset.pk, expected_revision=dataset.revision) as locked:
        evidence = register_evidence(locked, [provenance("dub"), provenance("reggae")])
        same_evidence = GenreGraphAttributionEvidence.objects.get(
            attribution__track=same, attribution__dataset=locked
        ).evidence
        rows = [
            (new, "dub", evidence["dub"]),
            (same, "dub", same_evidence),
            (changed, "french-dub", evidence["reggae"]),
        ]

        @contextmanager
        def on_step(name):
            steps.append(name)
            yield

        options = {"chunk_size": chunk_size, **({"on_step": on_step} if steps is not None else {})}
        _publish_staged(locked, rows, [new, bare, same, changed], **options)
    return new, bare, same, changed, same_token, changed_token, same_history


@pytest.mark.parametrize("chunk_size", [None, 2])
def test_staged_publication_touches_only_changed_tracks(dataset, chunk_size):
    steps = []
    new, bare, same, changed, same_token, changed_token, same_history = _first_publication(dataset, chunk_size, steps)
    assert steps == ["affected", "lock", "archive_before", "write", "state", "archive_after", "analyze"]
    assert assignment_snapshot(dataset=dataset, track_id=new.pk).keys() == {ref("dub")}
    assert assignment_revision(dataset, new) is not None
    # A new track without genre gets neither a state nor a history.
    assert assignment_revision(dataset, bare) is None
    assert not GenreGraphAttributionRevision.objects.filter(track_id=bare.pk).exists()
    # An unchanged track keeps its token and writes nothing.
    assert assignment_revision(dataset, same) == same_token
    assert GenreGraphAttributionRevision.objects.filter(track_id=same.pk).count() == same_history
    # A modified track archives the set before and after.
    after = assignment_revision(dataset, changed)
    assert after != changed_token
    assert GenreGraphAttributionRevision.objects.get(revision=changed_token).attributions.keys() == {ref("reggae")}
    assert GenreGraphAttributionRevision.objects.get(revision=after).attributions.keys() == {ref("french-dub")}
    # A new track is archived once, after the write.
    assert GenreGraphAttributionRevision.objects.filter(track_id=new.pk).count() == 1


def test_staged_publication_writes_never_read_their_target(dataset):
    """A statement reading the table it fills is planned on stale statistics: quadratic on a first load."""
    quote = connection.ops.quote_name
    written = {
        quote(model._meta.db_table)
        for model in (
            GenreGraphAttribution,
            GenreGraphAttributionEvidence,
            GenreGraphAssignmentState,
            GenreGraphAttributionRevision,
        )
    }
    marks = {}
    with CaptureQueriesContext(connection) as queries:

        def record(name):
            marks[name] = len(queries.captured_queries)

        steps = SimpleNamespace(append=record)
        _first_publication(dataset, None, steps)
    inserts = [
        query["sql"]
        for query in queries.captured_queries[marks["write"] : marks["analyze"]]
        if query["sql"].lstrip().upper().startswith("INSERT INTO")
    ]
    targets = [sql.split()[2] for sql in inserts]
    assert set(targets) <= written, targets
    assert set(targets) == written
    assert all(sql.count(target) == 1 for sql, target in zip(inserts, targets, strict=True))


def test_staged_publication_first_load_at_volume(dataset):
    count = 20000
    Track.objects.bulk_create([Track(title=f"Bulk {i}") for i in range(count)], batch_size=5000)
    quote = connection.ops.quote_name
    population, desired = "population_" + uuid4().hex, "desired_" + uuid4().hex
    with graph_write_transaction(key=dataset.pk, expected_revision=dataset.revision) as locked:
        evidence = register_evidence(locked, [provenance("dub")])["dub"]
        node = locked.nodes.get(identity=ref("dub")).pk
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE TEMPORARY TABLE {quote(population)} AS SELECT uuid AS track_id FROM "
                f"{quote(Track._meta.db_table)} WHERE title LIKE 'Bulk %%'"
            )
            cursor.execute(
                f"CREATE TEMPORARY TABLE {quote(desired)} AS "
                f"SELECT track_id, %s::bigint AS node_id, %s::bigint AS evidence_id FROM {quote(population)}",
                [node, evidence.pk],
            )
            publish_staged_attributions(dataset=locked, population=population, assignments=desired, chunk_size=7000)
    assert GenreGraphAttribution.objects.filter(dataset=dataset).count() == count
    assert GenreGraphAttributionEvidence.objects.filter(attribution__dataset=dataset).count() == count
    assert GenreGraphAssignmentState.objects.filter(dataset=dataset).count() == count
    assert GenreGraphAttributionRevision.objects.filter(dataset=dataset).count() == count
    sample = Track.objects.filter(title="Bulk 0").get()
    assert assignment_snapshot(dataset=dataset, track_id=sample.pk).keys() == {ref("dub")}


def _membership(dataset):
    return type(dataset).objects.values_list("membership_revision", flat=True).get(pk=dataset.pk)


def test_staged_publication_spans_chunks_and_bumps_membership_once(dataset):
    songs = tracks("C1", "C2", "C3", "C4", "C5")
    before = _membership(dataset)
    with graph_write_transaction(key=dataset.pk, expected_revision=dataset.revision) as locked:
        evidence = register_evidence(locked, [provenance("dub")])["dub"]
        _publish_staged(locked, [(song, "dub", evidence) for song in songs], songs, chunk_size=2)
    assert all(assignment_snapshot(dataset=dataset, track_id=song.pk).keys() == {ref("dub")} for song in songs)
    assert all(assignment_revision(dataset, song) is not None for song in songs)
    assert _membership(dataset) != before


def test_staged_publication_without_change_keeps_membership(dataset):
    (song,) = tracks("Stable")
    assign(dataset, song, "dub")
    evidence = GenreGraphAttributionEvidence.objects.get(attribution__track=song).evidence
    before = _membership(dataset)
    with graph_write_transaction(key=dataset.pk, expected_revision=dataset.revision) as locked:
        _publish_staged(locked, [(song, "dub", evidence)], [song])
    assert _membership(dataset) == before


def test_staged_publication_empties_an_existing_set(dataset):
    (song,) = tracks("Emptied")
    assign(dataset, song, "dub")
    before = assignment_revision(dataset, song)
    with graph_write_transaction(key=dataset.pk, expected_revision=dataset.revision) as locked:
        _publish_staged(locked, [], [song])
    assert not GenreGraphAttribution.objects.filter(track=song, dataset=dataset).exists()
    assert assignment_revision(dataset, song) != before


def test_staged_publication_write_failure_leaves_nothing(dataset):
    (song,) = tracks("Failing")

    @contextmanager
    def on_step(name):
        if name == "write":
            raise RuntimeError("Interrupted write")
        yield

    with graph_write_transaction(key=dataset.pk, expected_revision=dataset.revision) as locked:
        evidence = register_evidence(locked, [provenance("dub")])["dub"]
        with pytest.raises(RuntimeError, match="Interrupted"), transaction.atomic():
            _publish_staged(locked, [(song, "dub", evidence)], [song], on_step=on_step)
    assert not GenreGraphAttribution.objects.filter(track=song, dataset=dataset).exists()


def test_staged_publication_bypass_resets_after_error_and_guards_stay_active(dataset, django_user_model):
    (song,) = tracks("Guarded")

    def bypass_value():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('the_music_tree_genre_kit.staged_publication', true)")
            return cursor.fetchone()[0]

    seen = []

    @contextmanager
    def on_step(name):
        if name == "state":
            seen.append(bypass_value())
            raise RuntimeError("Interrupted publication")
        yield

    with graph_write_transaction(key=dataset.pk, expected_revision=dataset.revision) as locked:
        evidence = register_evidence(locked, [provenance("dub")])["dub"]
        with pytest.raises(RuntimeError, match="Interrupted"), transaction.atomic():
            _publish_staged(locked, [(song, "dub", evidence)], [song], on_step=on_step)
        assert seen == ["on"]
        assert bypass_value() != "on"
    owner = django_user_model.objects.create(username="private-owner")
    private = Track(title="Private", user=owner)
    Track.objects.bulk_create([private])
    with pytest.raises(IntegrityError), transaction.atomic():
        GenreGraphAttribution.objects.create(
            track=private, node=dataset.nodes.get(identity=ref("dub")), dataset=dataset
        )


@pytest.mark.parametrize("mutation", ["remove_evidence", "move_assignment"])
def test_direct_sql_assignment_mutations_invalidate_reviewed_tokens(dataset, mutation):
    (song,) = tracks("Direct SQL edit")
    assign(dataset, song, "dub")
    reviewed = assignment_revision(dataset, song)
    dataset.refresh_from_db()
    membership = dataset.membership_revision
    row = GenreGraphAttribution.objects.get(track=song, node__dataset=dataset)
    quote = connection.ops.quote_name
    with connection.cursor() as cursor:
        if mutation == "remove_evidence":
            cursor.execute(
                f"DELETE FROM {quote(GenreGraphAttributionEvidence._meta.db_table)} WHERE attribution_id = %s",
                [row.pk],
            )
        else:
            cursor.execute(
                f"UPDATE {quote(GenreGraphAttribution._meta.db_table)} SET node_id = %s WHERE id = %s",
                [dataset.nodes.get(identity=ref("french-dub")).pk, row.pk],
            )
    assert assignment_revision(dataset, song) != reviewed
    dataset.refresh_from_db()
    assert dataset.membership_revision != membership
    with pytest.raises(GraphRevisionConflict, match="assignments changed"):
        replace_track_attributions(
            key=dataset.pk,
            track_id=song.pk,
            attributions={},
            expected_revision=dataset.revision,
            expected_assignment_revision=reviewed,
        )


def test_restore_older_revision_requires_explicit_retirement_for_added_identity(dataset, payload):
    added = deepcopy(payload)
    added["nodes"].append({"id": ref("added"), "name": "Added", "isOverview": False})
    added["globalRoots"].append({"nodeId": ref("added"), "provenance": provenance("added-root")})
    updated = replace_graph(key=dataset.key, payload=added, expected_revision=dataset.revision)
    permanent = updated.nodes.get(identity=ref("added"))
    with pytest.raises(GraphValidationError, match="Retirements must name"):
        restore_graph(key=dataset.key, revision=dataset.revision, expected_revision=updated.revision)
    restored = restore_graph(
        key=dataset.key,
        revision=dataset.revision,
        expected_revision=updated.revision,
        retirements={permanent.identity: {"target": None, "provenance": provenance("restore-added")}},
    )
    permanent.refresh_from_db()
    assert not permanent.is_active
    reactivated = replace_graph(key=dataset.key, payload=added, expected_revision=restored.revision)
    assert reactivated.nodes.get(identity=permanent.identity).pk == permanent.pk


@pytest.mark.parametrize("retired", [False, True])
def test_permanent_nodes_cannot_be_deleted_and_recreated(dataset, payload, retired):
    node = dataset.nodes.get(identity=ref("french-dub"))
    if retired:
        replace_graph(
            key=dataset.key,
            payload=without_nodes(payload, "french-dub"),
            expected_revision=dataset.revision,
            retirements={node.identity: {"target": None, "provenance": provenance("delete-retired")}},
        )
    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"DELETE FROM {connection.ops.quote_name(node._meta.db_table)} WHERE id = %s", [node.pk])
    assert dataset.nodes.get(identity=node.identity).pk == node.pk


def test_retirement_preserves_single_assignment_constraint_and_evidence(dataset, payload):
    immediate_constraints()
    (song,) = tracks("Singular membership")
    assign(dataset, song, "french-dub")
    reviewed = assignment_revision(dataset, song)
    table = connection.ops.quote_name(GenreGraphAttribution._meta.db_table)
    # Model a consumer that enforces a single direct assignment independently of graph storage.
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE UNIQUE INDEX singular_consumer_assignment ON {table} (track_id)")
    try:
        updated = replace_graph(
            key=dataset.key,
            payload=without_nodes(payload, "french-dub"),
            expected_revision=dataset.revision,
            retirements={ref("french-dub"): {"target": ref("dub"), "provenance": provenance("retire")}},
        )
        assert assignment_snapshot(dataset=updated, track_id=song.pk) == {
            ref("dub"): [provenance("french-dub"), provenance("retire")]
        }
        assert GenreGraphAttributionRevision.objects.get(revision=reviewed).attributions == {
            ref("french-dub"): [provenance("french-dub")]
        }
        current = assignment_revision(updated, song)
        assert current != reviewed
        assert GenreGraphAttributionRevision.objects.get(revision=current).attributions == assignment_snapshot(
            dataset=updated, track_id=song.pk
        )
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP INDEX singular_consumer_assignment")


@pytest.mark.parametrize("has_assignment", [False, True])
def test_retirement_only_reads_the_retired_attribution_population(dataset, payload, has_assignment):
    unrelated = tracks(*(f"Unrelated {number}" for number in range(2048)))
    busy = node_of(dataset.pk, "dub")
    GenreGraphAttribution.objects.bulk_create(
        GenreGraphAttribution(dataset=dataset, node=busy, track=track) for track in unrelated
    )
    other = replace_graph(key="other", payload=payload, expected_revision=None)
    song = unrelated[0]
    assign(other, song, "french-dub")
    other_revision = assignment_revision(other, song)
    if has_assignment:
        (affected,) = tracks("Affected")
        assign(dataset, affected, "french-dub")
    unaffected_revision = assignment_revision(dataset, song)
    table = connection.ops.quote_name(GenreGraphAttribution._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(f"ANALYZE {table}")

    plans = []

    def explain_population(execute, sql, params, many, context):
        if sql.startswith('CREATE TEMPORARY TABLE "graph_retired_tracks_'):
            assert params == [dataset.pk, [node_of(dataset.pk, "french-dub").pk]]
            with connection.cursor() as cursor:
                cursor.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql.split(' AS', 1)[1]}", params)
                plan = cursor.fetchone()[0]
                plans.append((json.loads(plan) if isinstance(plan, str) else plan)[0]["Plan"])
        return execute(sql, params, many, context)

    decision = provenance("retire")
    with connection.execute_wrapper(explain_population), CaptureQueriesContext(connection) as queries:
        updated = replace_graph(
            key=dataset.pk,
            payload=without_nodes(payload, "french-dub"),
            expected_revision=dataset.revision,
            retirements={ref("french-dub"): {"target": ref("dub"), "provenance": decision}},
        )
    (plan,) = plans

    def indexes(step):
        return {step.get("Index Name")}.union(*(indexes(child) for child in step.get("Plans", ())))

    assert "graph_attribution_node_cover" in indexes(plan)
    assert plan["Actual Rows"] == int(has_assignment)
    assert not plan.get("Rows Removed by Filter", 0)
    assert assignment_revision(dataset, song) == unaffected_revision
    assert assignment_revision(other, song) == other_revision
    assert assignment_snapshot(dataset=other, track_id=song.pk) == {ref("french-dub"): [provenance("french-dub")]}
    assert GenreGraphEvidence.objects.filter(dataset=dataset, decision_id="retire").exists()
    assert not any(q["sql"].startswith(f"ANALYZE {table}") for q in queries)
    if has_assignment:
        assert assignment_snapshot(dataset=updated, track_id=affected.pk) == {
            ref("dub"): [provenance("french-dub"), decision]
        }
    else:
        assert not any("FOR UPDATE OF t" in q["sql"] for q in queries)


@pytest.mark.parametrize(
    ("changed", "analyzes"),
    [(0, False), (99, False), (100, True)],
)
def test_statistics_follow_only_material_changes(dataset, changed, analyzes):
    with connection.cursor() as cursor:
        cursor.execute("CREATE TEMPORARY TABLE analyzed_volume (id int)")
        cursor.execute("INSERT INTO analyzed_volume SELECT generate_series(1, 1000)")
        cursor.execute("ANALYZE analyzed_volume")

    with CaptureQueriesContext(connection) as queries, connection.cursor() as cursor:
        analyze_changed_tables(cursor, {"analyzed_volume": changed})

    assert any(q["sql"].startswith("ANALYZE") for q in queries) is analyzes


def test_statistics_are_gathered_for_a_table_that_has_none(dataset):
    with connection.cursor() as cursor:
        cursor.execute("CREATE TEMPORARY TABLE never_analyzed (id int)")

    with CaptureQueriesContext(connection) as queries, connection.cursor() as cursor:
        analyze_changed_tables(cursor, {"never_analyzed": 1})

    assert any(q["sql"].startswith("ANALYZE") for q in queries)


def immediate_constraints():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_assignment_api_rejects_several_nodes_per_track(dataset):
    (song,) = tracks("Two nodes")
    with pytest.raises(GraphValidationError, match="at most one node"):
        assign(dataset, song, "french-dub", "jamaican-dub")
    assert not GenreGraphAttribution.objects.exists()
    assign(dataset, song, "french-dub")
    archived = GenreGraphAttributionRevision.objects.get(revision=assignment_revision(dataset, song))
    archived.attributions = {ref("dub"): [provenance("a")], ref("reggae"): [provenance("b")]}
    with pytest.raises(GraphValidationError, match="at most one node"):
        replace_track_attributions(
            key=dataset.key,
            track_id=song.pk,
            attributions=archived.attributions,
            expected_revision=dataset.revision,
            expected_assignment_revision=assignment_revision(dataset, song),
        )


def test_assignments_are_scoped_per_dataset_and_denormalize_dataset(dataset, payload):
    other = replace_graph(key="other", payload=payload, expected_revision=None)
    (song,) = tracks("Both datasets")
    assign(dataset, song, "dub")
    assign(other, song, "reggae")
    assert set(GenreGraphAttribution.objects.filter(track=song).values_list("dataset_id", flat=True)) == {
        "reference",
        "other",
    }
    assert all(row.dataset_id == row.node.dataset_id for row in GenreGraphAttribution.objects.select_related("node"))


def test_database_rejects_second_node_for_a_track_and_dataset(dataset):
    (song,) = tracks("Direct SQL duplicate")
    assign(dataset, song, "dub")
    node = dataset.nodes.get(identity=ref("reggae"))
    with pytest.raises(IntegrityError), transaction.atomic():
        GenreGraphAttribution.objects.bulk_create([GenreGraphAttribution(track=song, node=node, dataset=dataset)])


def test_database_rejects_attribution_dataset_that_differs_from_node(dataset, payload):
    other = replace_graph(key="other", payload=payload, expected_revision=None)
    (song,) = tracks("Mismatched dataset")
    node = dataset.nodes.get(identity=ref("dub"))
    with transaction.atomic():
        immediate_constraints()
        with pytest.raises(IntegrityError):
            GenreGraphAttribution.objects.bulk_create([GenreGraphAttribution(track=song, node=node, dataset=other)])


def test_database_rejects_changing_attribution_dataset(dataset, payload):
    other = replace_graph(key="other", payload=payload, expected_revision=None)
    (song,) = tracks("Immutable dataset")
    assign(dataset, song, "dub")
    with transaction.atomic():
        immediate_constraints()
        with pytest.raises(IntegrityError):
            GenreGraphAttribution.objects.filter(track=song).update(dataset=other)


def test_staged_publication_rejects_several_nodes_per_track(dataset):
    (song,) = tracks("Staged duplicate")
    with graph_write_transaction(key=dataset.pk, expected_revision=dataset.revision) as locked:
        evidence = register_evidence(locked, [provenance("staged")])["staged"]
        population, desired = "population_" + uuid4().hex, "desired_" + uuid4().hex
        quote = connection.ops.quote_name
        pk = Track._meta.pk.get_db_prep_value(song.pk, connection)
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE TEMPORARY TABLE {quote(population)} (track_id uuid PRIMARY KEY)")
            cursor.execute(
                f"CREATE TEMPORARY TABLE {quote(desired)} (track_id uuid, node_id bigint, evidence_id bigint)"
            )
            cursor.execute(f"INSERT INTO {quote(population)} VALUES (%s)", [pk])
            cursor.executemany(
                f"INSERT INTO {quote(desired)} VALUES (%s, %s, %s)",
                [(pk, locked.nodes.get(identity=ref(name)).pk, evidence.pk) for name in ("dub", "reggae")],
            )
            with pytest.raises(GraphValidationError, match="at most one node"), transaction.atomic():
                publish_staged_attributions(dataset=locked, population=population, assignments=desired)
            cursor.execute(f"DROP TABLE {quote(desired)}")
            cursor.execute(f"DROP TABLE {quote(population)}")
    assert not GenreGraphAttribution.objects.exists()


# An outermost REPEATABLE READ snapshot cannot run inside the default test transaction.
_SNAPSHOT_DB = pytest.mark.django_db(transaction=True)


def _dataset_selects(queries):
    return [q["sql"] for q in queries if "the_music_tree_genre_kit_genregraphdataset" in q["sql"].lower()]


@_SNAPSHOT_DB
def test_read_transaction_reads_payload_from_the_revision_archive(dataset, payload):
    with CaptureQueriesContext(connection) as queries, graph_read_transaction(key=dataset.key) as snapshot:
        assert snapshot.revision == dataset.revision
        assert snapshot.contract_version == GRAPH_CONTRACT_VERSION
    selects = _dataset_selects(queries)
    assert selects
    assert all('"payload"' not in sql for sql in selects)
    with graph_read_transaction(key=dataset.key) as snapshot:
        assert current_payload(snapshot) == payload


def test_dataset_metadata_and_overview_flags_follow_replace_graph(dataset, payload):
    assert dataset.contract_version == payload["contractVersion"]
    assert dataset.curation_exported_on == datetime.fromisoformat(payload["curationExportedOn"])
    flags = dict(GenreGraphNode.objects.filter(dataset=dataset).values_list("identity", "is_overview"))
    assert flags == {node["id"]: node["isOverview"] for node in payload["nodes"]}
    changed = deepcopy(payload)
    changed["curationExportedOn"] = "2030-01-02T03:04:05Z"
    updated = replace_graph(key=dataset.key, payload=changed, expected_revision=dataset.revision)
    updated.refresh_from_db()
    assert updated.curation_exported_on == datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert dict(GenreGraphNode.objects.filter(dataset=updated).values_list("identity", "is_overview")) == flags


def test_merge_graph_nodes_retires_the_source_and_moves_attributions(dataset):
    (song,) = tracks("Roots")
    assign(dataset, song, "roots")
    source = node_of(dataset.key, "roots")
    merged = merge_graph_nodes(
        key=dataset.key,
        source=ref("roots"),
        target=ref("dub"),
        provenance=provenance("merge-roots-dub"),
        expected_revision=dataset.revision,
    )
    assert merged.revision != dataset.revision
    source.refresh_from_db()
    assert not source.is_active
    assert selected("dub") == {"Roots"}
    assert set(effective_attributions(key=dataset.key).values_list("node__identity", flat=True)) == {ref("dub")}


def test_merge_graph_nodes_replace_hands_the_source_placement_to_the_target(dataset):
    merged = merge_graph_nodes(
        key=dataset.key,
        source=ref("roots"),
        target=ref("dub"),
        provenance=provenance("replace-roots-dub"),
        expected_revision=dataset.revision,
        operation="replace",
    )
    assert merged.revision != dataset.revision
    stored = GenreGraph(current_payload(merged))
    assert ref("roots") not in stored.node_ids
    original = GenreGraph(current_payload(dataset))
    assert stored.parents(ref("dub"), "classification") == original.parents(ref("roots"), "classification")


def test_merge_graph_nodes_is_idempotent_and_checks_the_revision(dataset):
    merged = merge_graph_nodes(
        key=dataset.key,
        source=ref("roots"),
        target=ref("dub"),
        provenance=provenance("merge-roots-dub"),
        expected_revision=dataset.revision,
    )
    again = merge_graph_nodes(
        key=dataset.key,
        source=ref("roots"),
        target=ref("dub"),
        provenance=provenance("merge-roots-dub"),
        expected_revision=merged.revision,
    )
    assert again.revision == merged.revision
    assert GenreGraphRevision.objects.count() == 2
    with pytest.raises(GraphRevisionConflict, match="revision changed"):
        storage.merge_graph_nodes(
            key=dataset.key,
            source=ref("dub"),
            target=ref("reggae-fusion"),
            provenance=provenance("stale"),
            expected_revision=dataset.revision,
        )


def test_merge_graph_nodes_rejects_an_invalid_merge_without_writing(dataset):
    with pytest.raises(GraphValidationError, match="an overview and a non-overview"):
        storage.merge_graph_nodes(
            key=dataset.key,
            source=ref("dub"),
            target=ref("jamaica"),
            provenance=provenance("bad"),
            expected_revision=dataset.revision,
        )
    dataset.refresh_from_db()
    assert GenreGraphRevision.objects.count() == 1
    assert node_of(dataset.key, "dub").is_active


def test_restore_after_merge_reactivates_the_source(dataset):
    merged = merge_graph_nodes(
        key=dataset.key,
        source=ref("roots"),
        target=ref("dub"),
        provenance=provenance("merge-roots-dub"),
        expected_revision=dataset.revision,
    )
    restored = restore_graph(key=dataset.key, revision=dataset.revision, expected_revision=merged.revision)
    assert restored.nodes.get(identity=ref("roots")).is_active


def test_stale_contract_payload_requires_reimport(dataset, monkeypatch):
    monkeypatch.setattr(storage, "current_payload", lambda _dataset: {"contractVersion": 4})
    with pytest.raises(GraphValidationError, match="re-import required"):
        merge_graph_nodes(key=dataset.key, source="a", target="b", provenance={}, expected_revision=dataset.revision)


def contract_8_payload(payload):
    """The shape v8 stored: regional genres classified under global parents and no identity links."""
    legacy = deepcopy(payload)
    legacy["contractVersion"] = 8
    for edge in legacy["relations"]:
        if edge["type"] == "expression":
            edge["type"] = "classification"
    return legacy


def store_as_contract_8(legacy):
    """Point the dataset at a new v8 archive, as a deployment before contract 9 left it.

    Existing archives stay immutable, so the v9 revision is kept beside the legacy one.
    """
    revision = uuid4()
    GenreGraphRevision.objects.create(dataset_id="reference", revision=revision, payload=legacy)
    GenreGraphDataset.objects.filter(pk="reference").update(revision=revision, contract_version=8)
    return GenreGraphDataset.objects.get(pk="reference")


def test_v8_payloads_are_rejected_by_readers_and_restores(dataset, payload):
    legacy = contract_8_payload(payload)
    archived = store_as_contract_8(legacy)
    with pytest.raises(GraphValidationError, match="re-import required"):
        storage.load_stored_graph(legacy, key="reference")
    with pytest.raises(GraphValidationError, match="re-import required"):
        restore_graph(key="reference", revision=archived.revision, expected_revision=archived.revision)


def test_stale_or_invalid_candidates_leave_a_v8_revision_untouched(dataset, payload):
    legacy = contract_8_payload(payload)
    current = store_as_contract_8(legacy)
    accesses = GenreGraphAccess.objects.filter(dataset_id="reference").count()
    with pytest.raises(GraphRevisionConflict):
        replace_graph(key="reference", payload=payload, expected_revision=uuid4())
    with pytest.raises(GraphValidationError, match="Invalid graph contract"):
        replace_graph(key="reference", payload=legacy, expected_revision=current.revision)
    after = GenreGraphDataset.objects.get(pk="reference")
    assert after.revision == current.revision
    assert after.contract_version == 8
    assert GenreGraphRevision.objects.get(revision=current.revision).payload == legacy
    assert GenreGraphAccess.objects.filter(dataset_id="reference").count() == accesses


def test_reviewed_v9_replacement_rebuilds_indexes_and_keeps_the_v8_archive(dataset, payload):
    accesses = GenreGraphAccess.objects.filter(dataset_id="reference").count()
    legacy = contract_8_payload(payload)
    archived = store_as_contract_8(legacy)
    # Drop the access rows the v8 dataset had: the replacement must rebuild them rather than keep what it finds.
    GenreGraphAccess.objects.filter(dataset_id="reference").delete()
    updated = replace_graph(key="reference", payload=deepcopy(payload), expected_revision=archived.revision)
    updated.refresh_from_db()
    assert updated.contract_version == GRAPH_CONTRACT_VERSION == 9
    assert updated.revision != archived.revision
    assert storage.current_payload(updated) == payload
    assert GenreGraphRevision.objects.get(revision=archived.revision).payload == legacy
    assert GenreGraphAccess.objects.filter(dataset_id="reference").count() == accesses
    assert GenreGraphAccess.objects.filter(
        dataset_id="reference",
        scope="extended",
        ancestor=node_of("reference", "dub"),
        descendant=node_of("reference", "jamaican-dub"),
    ).exists()
    assert node_of("reference", "jamaican-dub").state == "regional"


def test_expressions_scope_without_descendants_selects_nothing(dataset):
    node = node_of(dataset.key, "dub")
    assert not select_tracks(Track.objects.all(), node=node, scope="expressions", include_descendants=False).exists()


@pytest.mark.django_db
def test_migration_0023_downgrade_clears_new_scope_rows_before_the_old_constraint_returns(dataset):
    migration = importlib.import_module("the_music_tree_genre_kit.migrations.0023_graph_access_scopes")
    # Operations reverse last to first: the delete must come after every constraint operation.
    reverse_clears = [
        i
        for i, op in enumerate(migration.Migration.operations)
        if getattr(op, "reverse_code", None) is migration.clear_new_access
    ]
    assert reverse_clears == [len(migration.Migration.operations) - 1]
    assert GenreGraphAccess.objects.filter(dataset=dataset, scope="restricted").exists()
    migration.clear_new_access(django_apps, None)
    assert not GenreGraphAccess.objects.exists()


@pytest.mark.django_db
def test_affected_select_keeps_exists_out_of_per_row_subplans(dataset):
    def subplans(node):
        if node.get("Parent Relationship") == "SubPlan":
            yield node
        for child in node.get("Plans", []):
            yield from subplans(child)

    quote = connection.ops.quote_name
    population, desired = quote("population_" + uuid4().hex), quote("desired_" + uuid4().hex)
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE TEMPORARY TABLE {population} (track_id uuid PRIMARY KEY)")
        cursor.execute(f"CREATE TEMPORARY TABLE {desired} (track_id uuid, node_id bigint, evidence_id bigint)")
        cursor.execute(f"INSERT INTO {population} SELECT gen_random_uuid() FROM generate_series(1, 20000)")
        cursor.execute(f"INSERT INTO {desired} SELECT track_id, 1, 1 FROM {population}")
        cursor.execute(f"ANALYZE {population}")
        cursor.execute(f"ANALYZE {desired}")
        # A tiny work_mem stands in for 16 M tracks at 256 MB: the hash no longer fits.
        cursor.execute("SET LOCAL work_mem = '64kB'")
        select, params = publication._affected_select(
            population=population,
            desired=desired,
            attribution=quote(GenreGraphAttribution._meta.db_table),
            link=quote(GenreGraphAttributionEvidence._meta.db_table),
            state=quote(GenreGraphAssignmentState._meta.db_table),
            dataset_pk=dataset.pk,
        )
        cursor.execute(f"EXPLAIN (FORMAT JSON) {select}", params)
        plan = cursor.fetchone()[0]
        plan = json.loads(plan) if isinstance(plan, str) else plan
    # A hashed SubPlan is built once; any other SubPlan is re-evaluated for each row.
    assert not [node for node in subplans(plan[0]["Plan"]) if not node["Subplan Name"].startswith("hashed")]


def test_selected_attributions_match_select_tracks(dataset):
    (song,) = tracks("Dub")
    assign(dataset, song, "dub")
    node = node_of(dataset.key, "world")
    for scope in GraphScope:
        attributions = selected_attributions(node=node, scope=scope)
        expected = set(select_tracks(Track.objects.all(), node=node, scope=scope).values_list("pk", flat=True))
        assert set(attributions.values_list("track_id", flat=True)) == expected
    own = selected_attributions(node=node_of(dataset.key, "dub"), include_descendants=False)
    assert list(own.values_list("track_id", flat=True)) == [song.pk]


def test_selected_attributions_empty_for_inactive_node_and_bare_expressions(dataset):
    (song,) = tracks("Dub")
    assign(dataset, song, "dub")
    node = node_of(dataset.key, "dub")
    assert not selected_attributions(node=node, scope=GraphScope.EXPRESSIONS, include_descendants=False).exists()
    node.is_active = False
    assert not selected_attributions(node=node).exists()
    with pytest.raises(GraphValidationError, match="Invalid selection scope"):
        selected_attributions(node=node, scope="bogus")


def vacuum_until_all_visible(table):
    """VACUUM succeeds without marking pages all-visible while another backend holds an older snapshot (#932)."""
    deadline = time.monotonic() + 30
    quoted = connection.ops.quote_name(table)
    with connection.cursor() as cursor:
        while True:
            # Autocommit (transaction=True): VACUUM cannot run inside a transaction block.
            cursor.execute(f"VACUUM (ANALYZE) {quoted}")
            cursor.execute("SELECT relpages, relallvisible FROM pg_class WHERE oid = %s::regclass", [quoted])
            pages, all_visible = cursor.fetchone()
            if pages == all_visible:
                return
            if time.monotonic() > deadline:
                pytest.fail(f"{table}: only {all_visible} of {pages} pages all-visible after 30 s")
            time.sleep(0.1)


@pytest.mark.django_db(transaction=True)
def test_vacuum_waits_for_an_older_snapshot(dataset):
    (song,) = tracks("Dub")
    assign(dataset, song, "dub")
    table = GenreGraphAttribution._meta.db_table
    quoted = connection.ops.quote_name(table)
    with psycopg.connect(**connection.get_connection_params()) as holder:
        holder.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        holder.execute("SELECT 1")
        with connection.cursor() as cursor:
            # New row versions, which the held snapshot cannot see.
            cursor.execute(f"UPDATE {quoted} SET track_id = track_id")
        release = threading.Timer(1, holder.rollback)
        release.start()
        try:
            vacuum_until_all_visible(table)
        finally:
            release.join()
    with connection.cursor() as cursor:
        cursor.execute("SELECT relallvisible = relpages FROM pg_class WHERE oid = %s::regclass", [quoted])
        assert cursor.fetchone() == (True,)


@pytest.mark.django_db(transaction=True)
def test_selected_attributions_read_an_index_only_scan(dataset):
    """Cold, each attribution heap page is a random read: a mid-size genre took 17 s on staging."""

    def plan_nodes(node):
        yield node
        for child in node.get("Plans", []):
            yield from plan_nodes(child)

    (song,) = tracks("Dub")
    assign(dataset, song, "dub")
    node = node_of(dataset.key, "world")
    table = GenreGraphAttribution._meta.db_table
    query, params = selected_attributions(node=node).values("track_id").query.sql_with_params()
    vacuum_until_all_visible(table)
    with transaction.atomic(), connection.cursor() as cursor:
        # A handful of rows is where a sequential or bitmap scan legitimately wins.
        cursor.execute("SET LOCAL enable_seqscan = off")
        cursor.execute("SET LOCAL enable_bitmapscan = off")
        cursor.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {query}", params)
        plan = cursor.fetchone()[0]
        plan = json.loads(plan) if isinstance(plan, str) else plan
    scans = [n for n in plan_nodes(plan[0]["Plan"]) if n.get("Relation Name") == table]
    assert scans, plan
    assert all(
        n["Node Type"] == "Index Only Scan"
        and n["Index Name"] == "graph_attribution_node_cover"
        and n["Heap Fetches"] == 0
        for n in scans
    ), plan
