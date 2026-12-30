import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import User
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_genre_graph import GenreGraph, GraphValidationError, with_derived_umbrellas
from the_music_tree_genre_kit.criteria.selection.coverage import CriteriaCoverage
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.genre_graph.assignments import assignment_snapshot
from the_music_tree_genre_kit.genre_graph.closure import replace_access
from the_music_tree_genre_kit.genre_graph.models import (
    GenreGraphAccess,
    GenreGraphAssignmentState,
    GenreGraphAttribution,
    GenreGraphAttributionRevision,
    GenreGraphDataset,
    GenreGraphNode,
    GenreGraphRevision,
)
from the_music_tree_genre_kit.genre_graph.storage import GraphRevisionConflict, current_payload, select_tracks

from grow.authentication.ApiKeyAuthentication import PipelineUser
from grow.authentication.Principal import Principal
from grow.curation.admin_rules import admin_provenance, upsert_admin_rule
from grow.curation.local_genres import ADDITIONS, ROOTS, find_local_genre_removal_error, held_local_genres
from grow.curation.rows import lock_writes
from grow.filtering.set.song.SongFilterSet import SongFilterSet
from grow.genre_graph import service
from grow.genre_graph.closure_projection import project_genre_closures
from grow.genre_graph.locations import project_genre_locations
from grow.genre_graph.models import (
    GenreClassificationParent,
    GenreClassificationRoot,
    GenreClosure,
    GenreGraphImport,
    GenreLocation,
    GenreRegion,
)
from grow.genre_graph.overview_transfers import apply_overview_transfers
from grow.genre_graph.parents import project_classification_parents
from grow.genre_graph.roots import WORLD_ROOT_ID
from grow.genre_graph.selection import select_songs
from grow.genre_graph.service import (
    DATASET_KEY,
    import_reference_graph,
    reference_dataset,
    restore_reference_graph,
    restore_song_attributions,
    set_song_genre,
    write_song_attributions,
)
from grow.genre_graph.song_materialization import membership_maintenance
from grow.genre_graph.song_selection import genre_tree
from grow.genre_graph.tmt_ids import mint_tmt_id
from grow.genre_music.catalogue_verification import derived_song_genres, verify_catalogue_counts
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.children.genre.GenreEssentialSong import GenreEssentialSong
from grow.model.criteria.children.genre.GenreManager import GenreManager
from grow.model.criteria.Criteria import Criteria
from grow.model.criteria.GenreTmtIdRedirect import GenreTmtIdRedirect
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationExport import CurationExport
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.curation.CurationSyncState import CurationSyncState
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.song.Song import Song
from grow.model.song.SongCurationManager import SongCurationManager
from grow.model.user.UserProfile import UserProfile
from grow.reference.models import PlaceRedirect
from tests.integration.criteria.catalogue.test_catalogue_projection_concurrency import in_connection
from tests.utils.curation_export import record_export, record_graph_export
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.openapi import assert_response_matches_schema
from tests.utils.song_graph import move_song_genre, reject_scalar_genre_projection

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def reference_configuration(db):
    # Response snapshots must own their transaction; transaction tests flush migration seeds.
    CriteriaType.objects.get_or_create(pk=0, defaults={"label": "genre"})
    GenreTreeVersion.objects.get_or_create(pk=1, defaults={"token": uuid4(), "closure_token": uuid4()})


def assignment_revision(song_id):
    return (
        GenreGraphAssignmentState.objects.filter(dataset_id="grow", track_id=song_id)
        .values_list("revision", flat=True)
        .first()
    )


@pytest.fixture
def payload():
    return json.loads((Path(__file__).parents[2] / "fixtures/genre_graph/regional-v6.json").read_text())


def import_graph(payload, mapping=None, revision=None):
    record_graph_export(payload)
    return import_reference_graph(
        payload=payload,
        mapping=mapping if mapping is not None else {node["id"]: None for node in payload["nodes"]},
        expected_revision=revision,
        curation_exported_on=payload["curationExportedOn"],
    )


def test_rename_only_writes_the_changed_genre_row(payload):
    _locate(payload, "LOCAL:french-reggae", _location("origin", "Q142", "P495"))
    original = import_graph(payload)
    mapping = GenreGraphImport.objects.get(pk=original.revision).mapping
    identity = "LOCAL:french-dub"

    def row_versions(model):
        table = connection.ops.quote_name(model._meta.db_table)
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT t.ctid::text FROM {table} t ORDER BY t.ctid")
            return [row[0] for row in cursor.fetchall()]

    unchanged_models = (
        Genre,
        GenreGraphNode,
        GenreGraphAccess,
        GenreClassificationParent,
        GenreClassificationRoot,
        GenreClosure,
        GenreLocation,
        GenreRegion,
    )
    with transaction.atomic():
        before = {model: row_versions(model) for model in unchanged_models}
        criteria_before = set(row_versions(Criteria))
        next(node for node in payload["nodes"] if node["id"] == identity)["name"] = "French dub style"
        import_graph(payload, mapping, original.revision)
        assert Genre.objects.get(pk=mapping[identity]).name == "French dub style"
        assert {model: row_versions(model) for model in unchanged_models} == before
        criteria_after = set(row_versions(Criteria))
        assert len(criteria_after - criteria_before) == len(criteria_before - criteria_after) == 1


def _projection_rows():
    querysets = (
        GenreGraphAccess.objects.values_list("ancestor_id", "scope", "descendant_id"),
        GenreClassificationParent.objects.values_list("child_id", "parent_id", "type"),
        GenreClassificationRoot.objects.values_list("genre_id"),
        GenreClosure.objects.values_list("ancestor_id", "scope", "descendant_id"),
        GenreLocation.objects.values_list("genre_id", "kind", "place_id", "sources"),
        GenreRegion.objects.values_list("genre_id", "region_id", "is_inherited"),
    )
    return [sorted(queryset.all(), key=str) for queryset in querysets]


def test_moving_a_subtree_and_changing_a_relation_role_matches_a_full_rebuild(payload):
    _locate(payload, "LOCAL:french-reggae", _location("origin", "Q142", "P495"))
    original = import_graph(payload)
    before = _projection_rows()
    for edge in payload["relations"]:
        if (edge["childId"], edge["parentId"]) == ("LOCAL:french-reggae", "LOCAL:france"):
            edge["parentId"] = "LOCAL:jamaica"
        elif (edge["childId"], edge["parentId"]) == ("LOCAL:kingdom-france", "LOCAL:france"):
            edge["type"] = "succession"
    dataset = _replace_graph(payload, original)
    incremental = _projection_rows()
    assert incremental != before

    with transaction.atomic():
        with membership_maintenance():
            for model in (
                GenreGraphAccess,
                GenreClassificationParent,
                GenreClassificationRoot,
                GenreClosure,
                GenreLocation,
                GenreRegion,
            ):
                model.objects.all().delete()
            stored = current_payload(dataset)
            graph = GenreGraph(stored)
            replace_access(
                dataset, graph, {node.identity: node for node in GenreGraphNode.objects.filter(dataset=dataset)}
            )
            project_classification_parents(stored)
            project_genre_locations(graph)
            project_genre_closures(dataset.pk)
            assert _projection_rows() == incremental
        transaction.set_rollback(True)


def _homonyms(payload):
    for node in payload["nodes"]:
        if node["id"] in {"LOCAL:france", "LOCAL:jamaica"}:
            node["name"] = "music of Mesopotamia"
            country = node["id"] == "LOCAL:france"
            node["place"] = {
                "id": "Q1" if country else "Q2",
                "name": "Mesopotamia",
                "isOngoing": False,
                "kind": "country" if country else "cultural_region",
            }
    return payload


def test_overview_names_are_one_projection_and_live_overrides_are_reversible(payload):
    dataset = import_graph(_homonyms(payload))
    ids = {"LOCAL:france", "LOCAL:jamaica"}
    expected = {"music of Mesopotamia (country)", "music of Mesopotamia (cultural region)"}
    assert {row["name"] for row in Genre.objects.region_lexicon(ids, {})} == expected
    assert {row["name"] for row in Genre.objects.search("Mesopotamia", 2)} == expected
    assert {row["name"] for row in genre_tree(dataset.revision)["nodes"] if "Mesopotamia" in row["name"]} == expected
    token = GenreTreeVersion.objects.get(pk=1).token
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=settings.CURATION_API_KEY)
    kwargs = {"list_name": "label_overrides"}
    row = {"item_id": "LOCAL:france", "display_label": "Ancient Mesopotamia", "reason": "reviewed"}
    response = client.post(reverse("curation-entries", kwargs=kwargs), {"row": row}, format="json")
    assert response.status_code == 201, response.content
    assert GenreTreeVersion.objects.get(pk=1).token != token
    curated = {"Ancient Mesopotamia", "music of Mesopotamia"}
    assert {r["name"] for r in Genre.objects.region_lexicon(ids, {})} == curated
    dataset = import_graph(_with_own_export(payload), revision=dataset.revision)
    assert {r["name"] for r in Genre.objects.region_lexicon(ids, {})} == curated
    entry = CurationEntry.objects.get(**kwargs, key="LOCAL:france")
    assert client.delete(reverse("curation-entry", kwargs={**kwargs, "uuid": entry.pk})).status_code == 204
    assert {r["name"] for r in Genre.objects.region_lexicon(ids, {})} == expected


def test_overview_countries_name_homonyms_of_the_same_kind(payload):
    spain, france = {"id": "Q29", "name": "Spain"}, {"id": "Q142", "name": "France"}
    for node in _homonyms(payload)["nodes"]:
        if node["id"] in {"LOCAL:france", "LOCAL:jamaica"}:
            node["place"]["kind"] = "cultural_region"
            node["place"]["countries"] = [spain] if node["id"] == "LOCAL:france" else [spain, france]
    dataset = import_graph(payload)
    ids = {"LOCAL:france", "LOCAL:jamaica"}
    expected = {"music of Mesopotamia (Spain)", "music of Mesopotamia (France, Spain)"}
    assert {row["name"] for row in Genre.objects.region_lexicon(ids, {})} == expected
    assert {row["name"] for row in Genre.objects.search("Mesopotamia", 2)} == expected
    assert {row["name"] for row in genre_tree(dataset.revision)["nodes"] if "Mesopotamia" in row["name"]} == expected


def test_curated_label_clashing_with_another_node_is_refused(payload):
    import_graph(_homonyms(payload))
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=settings.CURATION_API_KEY)
    kwargs = {"list_name": "label_overrides"}
    url = reverse("curation-entries", kwargs=kwargs)
    row = {"item_id": "LOCAL:france", "display_label": "Ancient Mesopotamia", "reason": "reviewed"}
    assert client.post(url, {"row": row}, format="json").status_code == 201
    clash = client.post(url, {"row": {**row, "item_id": "LOCAL:jamaica"}}, format="json")
    assert clash.status_code == 400, clash.content
    assert "LOCAL:france" in clash.content.decode()
    entry = CurationEntry.objects.get(**kwargs, key="LOCAL:france")
    detail = reverse("curation-entry", kwargs={**kwargs, "uuid": entry.pk})
    # The raw name of the uncurated homonym is taken too.
    assert client.patch(detail, {"row": {"display_label": "music of Mesopotamia"}}, format="json").status_code == 400
    assert client.patch(detail, {"row": {"display_label": "Ancient Mesopotamia"}}, format="json").status_code == 200


def test_curated_label_clashing_with_the_qualified_name_another_node_shows_is_refused(payload):
    import_graph(_homonyms(payload))
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=settings.CURATION_API_KEY)
    url = reverse("curation-entries", kwargs={"list_name": "label_overrides"})
    # France is shown as "music of Mesopotamia (country)": the raw names alone don't hold it.
    row = {"item_id": "LOCAL:jamaica", "display_label": "music of Mesopotamia (country)", "reason": "reviewed"}
    clash = client.post(url, {"row": row}, format="json")
    assert clash.status_code == 400, clash.content
    assert "LOCAL:france" in clash.content.decode()


def test_patch_moving_a_label_override_to_another_node_is_not_refused_by_its_old_node(payload):
    import_graph(_homonyms(payload))
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=settings.CURATION_API_KEY)
    kwargs = {"list_name": "label_overrides"}
    row = {"item_id": "LOCAL:france", "display_label": "Ancient Mesopotamia", "reason": "reviewed"}
    assert client.post(reverse("curation-entries", kwargs=kwargs), {"row": row}, format="json").status_code == 201
    entry = CurationEntry.objects.get(**kwargs, key="LOCAL:france")
    detail = reverse("curation-entry", kwargs={**kwargs, "uuid": entry.pk})
    moved = client.patch(detail, {"row": {"item_id": "LOCAL:jamaica"}}, format="json")
    assert moved.status_code == 200, moved.content
    assert CurationEntry.objects.get(**kwargs, key="LOCAL:jamaica").values["display_label"] == "Ancient Mesopotamia"


def test_admin_rename_to_a_label_another_node_shows_is_refused(payload):
    import_graph(_homonyms(payload))
    actor = User.objects.create_user(username="curator")
    UserProfile.objects.create(user=actor, pseudo="curator")
    CurationEntry.objects.upsert(
        "label_overrides", {"item_id": "LOCAL:france", "display_label": "Ancient Mesopotamia", "reason": "reviewed"}
    )
    jamaica = Genre.objects.get(genre_graph_id="LOCAL:jamaica")
    with pytest.raises(AppValidationException):
        Genre.objects.update_instance(jamaica, actor=actor, name="Ancient Mesopotamia")
    assert not CurationEntry.objects.filter(list_name="label_overrides", key="LOCAL:jamaica").exists()


def test_conflict_group_swap_of_overview_labels_is_accepted(payload):
    import_graph(_homonyms(payload))
    actor = User.objects.create_user(username="curator")
    UserProfile.objects.create(user=actor, pseudo="curator")
    france = Genre.objects.get(genre_graph_id="LOCAL:france")
    jamaica = Genre.objects.get(genre_graph_id="LOCAL:jamaica")
    Genre.objects.update_instance(france, actor=actor, name="Ancient A")
    Genre.objects.update_instance(jamaica, actor=actor, name="Ancient B")
    Genre.objects.validate_name_conflict_group(names={france.uuid: "Ancient B", jamaica.uuid: "Ancient A"}, actor=actor)
    france.refresh_from_db()
    jamaica.refresh_from_db()
    assert (france.name, jamaica.name) == ("Ancient B", "Ancient A")
    labels = dict(
        CurationEntry.objects.filter(list_name="label_overrides", key__startswith="LOCAL:").values_list(
            "key", "values__display_label"
        )
    )
    assert labels == {"LOCAL:france": "Ancient B", "LOCAL:jamaica": "Ancient A"}


def test_conflict_group_refuses_a_label_another_node_shows(payload):
    import_graph(_homonyms(payload))
    actor = User.objects.create_user(username="curator")
    UserProfile.objects.create(user=actor, pseudo="curator")
    CurationEntry.objects.upsert(
        "label_overrides", {"item_id": "LOCAL:france", "display_label": "Ancient Mesopotamia", "reason": "reviewed"}
    )
    jamaica = Genre.objects.get(genre_graph_id="LOCAL:jamaica")
    with pytest.raises(AppValidationException) as error:
        Genre.objects.validate_name_conflict_group(names={jamaica.uuid: "Ancient Mesopotamia"}, actor=actor)
    assert set(error.value.detail) == {str(jamaica.uuid)}
    assert not CurationEntry.objects.filter(list_name="label_overrides", key="LOCAL:jamaica").exists()


def test_conflict_group_refuses_a_qualified_label_another_node_shows(payload):
    import_graph(_homonyms(payload))
    actor = User.objects.create_user(username="curator")
    UserProfile.objects.create(user=actor, pseudo="curator")
    jamaica = Genre.objects.get(genre_graph_id="LOCAL:jamaica")
    label = "music of Mesopotamia \uff08country\uff09"
    # Full-width parentheses: the same label as France's qualified name, which the batch must not displace.
    with pytest.raises(AppValidationException) as error:
        Genre.objects.validate_name_conflict_group(names={jamaica.uuid: label}, actor=actor)
    assert error.value.detail[str(jamaica.uuid)]["message"] == (
        f'Can\'t record this edit in label_overrides: "{label}" is already shown by LOCAL:france'
    )
    assert Genre.objects.get(genre_graph_id="LOCAL:france").name == "music of Mesopotamia (country)"
    assert not CurationEntry.objects.filter(list_name="label_overrides", key="LOCAL:jamaica").exists()


def test_admin_rename_into_a_name_a_curated_wikidata_genre_left(payload):
    changed = deepcopy(payload)
    for identity, name in (("Q900001", "Steppers"), ("Q900002", "Ska")):
        changed["nodes"].append({"id": identity, "name": name, "isOverview": False, "isUmbrella": False})
        changed["globalRoots"].append(_global_root(identity))
    # A null mapping only binds a node to a legacy genre carrying its wikidata_id, so the QIDs need one.
    factory = ModelFixtureFactory(None)
    steppers = factory.create_genre("Steppers", wikidata_id="Q900001")
    ska = factory.create_genre("Ska", wikidata_id="Q900002")
    import_graph(_with_own_export(changed))
    actor = User.objects.create_user(username="curator")
    UserProfile.objects.create(user=actor, pseudo="curator")
    steppers.refresh_from_db()
    ska.refresh_from_db()
    Genre.objects.update_instance(steppers, actor=actor, name="Steppers style")
    Genre.objects.update_instance(ska, actor=actor, name="Steppers")
    labels = dict(
        CurationEntry.objects.filter(list_name="label_overrides", key__startswith="Q9000").values_list(
            "key", "values__display_label"
        )
    )
    assert labels == {"Q900001": "Steppers style", "Q900002": "Steppers"}


def test_admin_rename_into_a_name_a_local_genre_left(payload):
    changed = deepcopy(payload)
    changed["nodes"].append({"id": "Q900001", "name": "Steppers", "isOverview": False, "isUmbrella": False})
    changed["globalRoots"].append(_global_root("Q900001"))
    steppers = ModelFixtureFactory(None).create_genre("Steppers", wikidata_id="Q900001")
    import_graph(_with_own_export(changed))
    actor = User.objects.create_user(username="curator")
    UserProfile.objects.create(user=actor, pseudo="curator")
    reggae = Genre.objects.get(genre_graph_id="LOCAL:reggae")
    steppers.refresh_from_db()
    # Nothing is imported between the two writes: the local genre's new name must free its old one at once.
    Genre.objects.update_instance(reggae, actor=actor, name="Reggae roots")
    Genre.objects.update_instance(steppers, actor=actor, name="Reggae")
    steppers.refresh_from_db()
    assert steppers.name == "Reggae"
    assert not CurationEntry.objects.filter(list_name="label_overrides", key="LOCAL:reggae").exists()


def test_group_rename_frees_a_local_genre_name_for_a_wikidata_genre(payload):
    changed = deepcopy(payload)
    changed["nodes"].append({"id": "Q900001", "name": "Steppers", "isOverview": False, "isUmbrella": False})
    changed["globalRoots"].append(_global_root("Q900001"))
    steppers = ModelFixtureFactory(None).create_genre("Steppers", wikidata_id="Q900001")
    import_graph(_with_own_export(changed))
    actor = User.objects.create_user(username="curator")
    UserProfile.objects.create(user=actor, pseudo="curator")
    reggae = Genre.objects.get(genre_graph_id="LOCAL:reggae")
    Genre.objects.validate_name_conflict_group(
        names={steppers.uuid: "Reggae", reggae.uuid: "Reggae roots"}, actor=actor
    )
    steppers.refresh_from_db()
    reggae.refresh_from_db()
    assert (steppers.name, reggae.name) == ("Reggae", "Reggae roots")


def test_admin_rename_of_bound_local_overview_survives_publication(payload):
    original = import_graph(_homonyms(payload))
    actor = User.objects.create_user(username="curator")
    UserProfile.objects.create(user=actor, pseudo="curator")
    genre = Genre.objects.get(genre_graph_id="LOCAL:france")
    Genre.objects.update_instance(genre, actor=actor, name="Ancient Mesopotamia")
    assert Genre.objects.get(genre_graph_id="LOCAL:jamaica").name == "music of Mesopotamia"
    import_graph(_with_own_export(payload), revision=original.revision)
    genre.refresh_from_db()
    assert genre.name == "Ancient Mesopotamia"


def test_merge_removes_unneeded_qualifier(payload):
    import_graph(_homonyms(payload))
    source = Genre.objects.get(genre_graph_id="LOCAL:jamaica")
    target = Genre.objects.get(genre_graph_id="LOCAL:france")
    service.merge_reference_genres(source=source, target=target, provenance=_retirement(None)["provenance"])
    target.refresh_from_db()
    assert target.name == "music of Mesopotamia"


def test_replace_hands_the_source_placement_to_the_target(payload):
    import_graph(_homonyms(payload))
    source = Genre.objects.get(genre_graph_id="LOCAL:jamaica")
    target = Genre.objects.get(genre_graph_id="LOCAL:france")
    before = GenreGraph(current_payload(service.reference_dataset()))
    source_parents = before.parents("LOCAL:jamaica", "classification")
    assert source_parents
    service.merge_reference_genres(
        source=source,
        target=target,
        provenance=_retirement(None)["provenance"],
        operation="replace",
    )
    after = GenreGraph(current_payload(service.reference_dataset()))
    assert "LOCAL:jamaica" not in after.node_ids
    assert after.parents("LOCAL:france", "classification") == source_parents


def test_merge_rejects_an_unknown_operation_without_writing(payload):
    import_graph(_homonyms(payload))
    source = Genre.objects.get(genre_graph_id="LOCAL:jamaica")
    target = Genre.objects.get(genre_graph_id="LOCAL:france")
    revision = service.reference_dataset().revision
    with pytest.raises(GraphValidationError, match="Unknown merge operation"):
        service.merge_reference_genres(
            source=source,
            target=target,
            provenance=_retirement(None)["provenance"],
            operation="absorb",
        )
    assert service.reference_dataset().revision == revision
    source.refresh_from_db()
    assert source.genre_graph_id == "LOCAL:jamaica"


def test_overview_finding_anchors_on_an_undecided_overview():
    nodes = [
        {"id": "LOCAL:a-regular", "name": "music of X", "isOverview": False},
        {"id": "LOCAL:b-overview", "name": "music of X", "isOverview": True, "place": {}},
    ]
    service._project_overview_names(nodes)
    finding = CurationReviewItem.objects.get(reason="overview_name_ambiguous")
    assert finding.item_id == "LOCAL:b-overview"
    assert finding.evidence["members"] == ["LOCAL:a-regular", "LOCAL:b-overview"]


def test_overview_finding_replaced_atomically(payload, monkeypatch):
    changed = deepcopy(_homonyms(payload))
    for node in payload["nodes"]:
        node.pop("place", None)
    original = import_graph(payload)
    findings = CurationReviewItem.objects.filter(reason="overview_name_ambiguous")
    assert findings.get().evidence["members"] == ["LOCAL:france", "LOCAL:jamaica"]
    with monkeypatch.context() as patch:

        def fail(_self):
            raise RuntimeError("after projection")

        patch.setattr(service.SongMaterialization, "finish", fail)
        with pytest.raises(RuntimeError, match="after projection"):
            import_graph(changed, revision=original.revision)
    assert findings.count() == 1
    assert Genre.objects.filter(_name="music of Mesopotamia").count() == 2
    updated = import_graph(changed, revision=original.revision)
    assert not findings.exists()
    next(n for n in changed["nodes"] if n["id"] == "LOCAL:france")["name"] = "France"
    import_graph(changed, revision=updated.revision)
    assert Genre.objects.get(genre_graph_id="LOCAL:jamaica").name == "music of Mesopotamia"


def test_v8_reads_and_replacement_with_retirement_and_stale_replay(payload, monkeypatch):
    original = import_graph(payload)
    archived = current_payload(original)
    archived["contractVersion"] = 8
    for edge in archived["relations"]:
        if edge["type"] == "expression":
            edge["type"] = "classification"
    # The v8 cross-scope classifications granted the same access, but were also projected as parents.
    service.project_classification_parents(archived)
    receipt = GenreGraphImport.objects.get(pk=original.revision)
    original.revision = uuid4()
    GenreGraphRevision.objects.create(dataset=original, revision=original.revision, payload=archived)
    GenreGraphImport.objects.create(
        revision=original.revision, mapping=receipt.mapping, curation_exported_on=receipt.curation_exported_on
    )
    GenreGraphDataset.objects.filter(pk=original.pk).update(contract_version=8, revision=original.revision)
    assert "LOCAL:dub" in GenreManager._graph_parents("LOCAL:jamaican-dub")
    url = reverse("reference-graph")
    loaded = APIClient().get(url)
    assert loaded.status_code == 200, loaded.data
    result = assert_response_matches_schema(loaded, url)
    assert result["graph"] == archived
    assert graph_client("pipeline").get(reverse("curation-export")).status_code == 200
    assert service.reference_overview_flags({"LOCAL:france"})["LOCAL:france"]
    song = ModelFixtureFactory(None).create_song("French dub", None)
    move_song_genre(song, Genre.objects.get(genre_graph_id="LOCAL:french-dub"))
    changed = _without_identity(_homonyms(payload), "LOCAL:french-dub")
    mapping = result["mapping"]
    mapping.pop("LOCAL:french-dub")
    args = {
        "payload": changed,
        "mapping": mapping,
        "expected_revision": original.revision,
        "curation_exported_on": changed["curationExportedOn"],
        "retirements": {"LOCAL:french-dub": _retirement("LOCAL:jamaican-dub")},
    }
    with monkeypatch.context() as patch:

        def fail(_self):
            raise RuntimeError("rollback")

        patch.setattr(service.SongMaterialization, "finish", fail)
        with pytest.raises(RuntimeError, match="rollback"):
            import_reference_graph(**args)
    assert service.reference_dataset().contract_version == 8
    assert service.reference_dataset().revision == original.revision
    updated = import_reference_graph(**args)
    assert updated.revision != original.revision and updated.contract_version == 9
    assert GenreGraphImport.objects.get(pk=updated.revision).mapping == mapping
    assert current_payload(original) == archived
    assert "LOCAL:dub" not in GenreManager._graph_parents("LOCAL:jamaican-dub")
    assert not _node("LOCAL:french-dub").is_active
    assert list(select_tracks(Song.objects.all(), node=_node("LOCAL:dub"), scope="expressions")) == [song]
    assert Genre.objects.get(genre_graph_id="LOCAL:france").name == "music of Mesopotamia (country)"
    assert import_reference_graph(**args).revision == updated.revision
    with pytest.raises(GraphRevisionConflict):
        import_reference_graph(**{**args, "retirements": {}})


def test_e03_preserves_bindings_songs_duplicate_labels_and_retry(payload):
    factory = ModelFixtureFactory(None)
    dub = factory.create_genre("Dub")
    song = factory.create_song("Assigned", dub)
    genreless = factory.create_song("Unknown", None, youtube_video_id=None)
    mapping = {node["id"]: None for node in payload["nodes"]}
    mapping["LOCAL:dub"] = str(dub.pk)
    dataset = import_graph(payload, mapping)
    dub.refresh_from_db()
    assert dub.graph_node.identity == "LOCAL:dub"
    assert Song.objects.filter(pk__in=[song.pk, genreless.pk]).count() == 2
    assert Genre.objects.filter(_name="Dub").count() == 4
    # The import does not copy the legacy column into attributions: the song is attributed once the graph exists.
    move_song_genre(song, dub)
    assert list(GenreGraphAttribution.objects.values_list("track_id", "node__identity")) == [(song.pk, "LOCAL:dub")]
    assert import_graph(payload, mapping, dataset.revision).revision == dataset.revision
    assert GenreGraphImport.objects.count() == 1
    assert list(select_tracks(Song.objects.all(), node=_node("LOCAL:dub"))) == [song]
    assert not select_tracks(Song.objects.all(), node=_node("LOCAL:jamaica")).exists()


def test_null_mapping_adopts_the_legacy_genre_with_that_wikidata_id(payload):
    factory = ModelFixtureFactory(None)
    dub = factory.create_genre("Dub", wikidata_id="LOCAL:dub")
    song = factory.create_song("Assigned", dub)
    dataset = import_graph(payload)
    dub.refresh_from_db()
    assert dub.graph_node.identity == "LOCAL:dub"
    assert Genre.objects.filter(_name="Dub").count() == 4
    move_song_genre(song, dub)
    assert list(GenreGraphAttribution.objects.values_list("track_id", "node__identity")) == [(song.pk, "LOCAL:dub")]
    assert import_graph(payload, None, dataset.revision).revision == dataset.revision
    assert Genre.objects.get(pk=dub.pk).graph_node.identity == "LOCAL:dub"


def test_null_mapping_without_a_legacy_genre_creates_a_new_node(payload):
    dataset = import_graph(payload)
    assert Genre.objects.filter(graph_node__dataset=dataset).count() == len(payload["nodes"])


def test_null_mapping_refuses_ambiguous_or_owned_wikidata_ids(payload):
    factory = ModelFixtureFactory(None)
    factory.create_genre("Dub", wikidata_id="LOCAL:dub")
    factory.create_genre("Dub bis", wikidata_id="LOCAL:dub")
    with pytest.raises(GraphValidationError, match="Several genres share"):
        import_graph(payload)
    assert GenreGraphImport.objects.count() == 0


def test_null_mapping_refuses_a_genre_owned_by_another_identity(payload):
    import_graph(payload)
    Genre.objects.filter(graph_node__identity="LOCAL:roots").update(wikidata_id="LOCAL:new")
    with pytest.raises(GraphValidationError, match="already belongs to identity LOCAL:roots"):
        service._legacy_genres(["LOCAL:new"])


def test_import_writes_the_node_identity_as_wikidata_id(payload):
    long_identity = "LOCAL:french-bluegrass-from-a-very-long-region-name"
    renamed = json.dumps(payload).replace('"LOCAL:dub"', '"Q9759"')
    payload = json.loads(renamed.replace('"LOCAL:french-bluegrass"', f'"{long_identity}"'))
    import_graph(payload)
    stored = dict(
        Genre.objects.filter(genre_graph_id__in=["Q9759", long_identity]).values_list("genre_graph_id", "wikidata_id")
    )
    assert stored == {"Q9759": "Q9759", long_identity: long_identity}


def test_publication_writes_wikidata_id_on_a_bound_genre_without_one(payload):
    dataset = import_graph(payload)
    Genre.objects.filter(genre_graph_id="LOCAL:dub").update(wikidata_id=None)
    changed = deepcopy(payload)
    for node in changed["nodes"]:
        if node["id"] == "LOCAL:dub":
            node["name"] = "Renamed dub"
    import_graph(changed, GenreGraphImport.objects.get(pk=dataset.revision).mapping, dataset.revision)
    assert Genre.objects.get(genre_graph_id="LOCAL:dub").wikidata_id == "LOCAL:dub"


def _curator():
    actor = User.objects.create_user(username="curator")
    UserProfile.objects.create(user=actor, pseudo="curator")
    return actor


def _declare_local_genres(actor, *item_ids):
    for item_id in item_ids:
        row = {"item_id": item_id, "is_overview": False, "label": f"music of {item_id}", "reason": "test"}
        upsert_admin_rule("genre_additions", row, actor, provenance=admin_provenance(actor, "genre-addition"))


def test_bound_local_overview_is_not_a_held_genre(payload):
    import_graph(payload)
    held = held_local_genres()
    assert "LOCAL:dub" in held
    assert "LOCAL:france" not in held
    assert find_local_genre_removal_error({ADDITIONS: set(), ROOTS: set()}, [], ["LOCAL:france"]) is None


def test_reparent_under_a_bound_local_overview_is_refused(payload):
    import_graph(payload)
    genre = Genre.objects.get(genre_graph_id="LOCAL:roots")
    overview = Genre.objects.get(genre_graph_id="LOCAL:france")
    actor = _curator()
    _declare_local_genres(actor, "LOCAL:roots")
    # A stored overview: the curation writes refuse declaring one by hand.
    CurationEntry.objects.create(
        list_name="genre_additions",
        key="LOCAL:france",
        values={
            "item_id": "LOCAL:france",
            "is_overview": True,
            "label": "music of France",
            "decision_id": "d-france",
            "decision_source": "gold",
            "reason": "test",
        },
    )
    with pytest.raises(AppValidationException, match="regional or excluded genre can't become a new parent"):
        Genre.objects.update_instance(genre, actor=actor, parent=overview)
    assert not GenreEdgeRule.objects.filter(item_id="LOCAL:roots").exists()


def test_local_genre_with_a_classification_edge_can_still_be_excluded(payload):
    import_graph(payload)
    actor = _curator()
    _declare_local_genres(actor, "LOCAL:roots", "LOCAL:reggae")
    GenreEdgeRule.objects.upsert("classification", "LOCAL:roots", "LOCAL:reggae", action="assert", reason="test")
    genre = Genre.objects.get(genre_graph_id="LOCAL:roots")
    Genre.objects.exclude_instance(genre, "theme", actor=actor)
    genre.refresh_from_db()
    assert genre.is_excluded


def test_local_overview_cannot_be_assigned_to_a_song(payload):
    import_graph(payload)
    song = ModelFixtureFactory(None).create_song("Song", None, musicbrainz_recording_id=uuid4())
    overview = Genre.objects.get(genre_graph_id="LOCAL:france")
    with pytest.raises(AppValidationException, match="overview"):
        SongCurationManager().assign_genre([song], overview, actor=_curator())


def _nodeless_message(*genres):
    listed = ", ".join(f"{genre.name} ({genre.pk})" for genre in genres)
    return f"Genres without a node in the reference graph ({len(genres)}); map or delete them: {listed}"


@pytest.mark.parametrize("is_excluded", [False, True])
def test_genre_without_node_refuses_the_first_import(payload, is_excluded):
    orphan = ModelFixtureFactory(None).create_genre("Orphan")
    Genre.objects.filter(pk=orphan.pk).update(is_excluded=is_excluded)
    child = ModelFixtureFactory(None).create_genre("Child", parent=orphan)

    with pytest.raises(GraphValidationError) as error:
        import_graph(payload)

    assert str(error.value) == _nodeless_message(child, orphan)
    assert not GenreGraphImport.objects.exists()
    assert not GenreGraphDataset.objects.exists()
    assert set(Genre.objects.values_list("pk", "parent_id", "graph_node_id")) == {
        (orphan.pk, None, None),
        (child.pk, None, None),
    }


@pytest.mark.parametrize("renamed", [True, False])
def test_genre_without_node_refuses_a_later_import_without_any_change(payload, renamed):
    dataset = import_graph(payload)
    mapping = GenreGraphImport.objects.get(pk=dataset.revision).mapping
    orphan = ModelFixtureFactory(None).create_genre("Orphan")
    changed = deepcopy(payload)
    if renamed:
        changed["nodes"][0]["name"] = "Renamed"
    names = dict(Genre.objects.values_list("pk", "_name"))
    published = current_payload(dataset)

    with pytest.raises(GraphValidationError) as error:
        import_graph(changed, mapping, dataset.revision)

    assert str(error.value) == _nodeless_message(orphan)
    dataset.refresh_from_db()
    assert GenreGraphImport.objects.get().revision == dataset.revision
    assert current_payload(dataset) == published
    assert dict(Genre.objects.values_list("pk", "_name")) == names


def test_nodeless_genres_are_listed_up_to_the_limit_and_all_logged(payload, caplog):
    genres = [ModelFixtureFactory(None).create_genre(f"Orphan {n:02}") for n in range(21)]

    with pytest.raises(GraphValidationError) as error:
        import_graph(payload)

    message = str(error.value)
    assert message.startswith("Genres without a node in the reference graph (21); map or delete them: ")
    assert message.endswith(f"Orphan 19 ({genres[19].pk}), and 1 more")
    assert f"Orphan 20 ({genres[20].pk})" in caplog.text


def test_e03_identity_cannot_be_rebound(payload):
    dataset = import_graph(payload)
    mapping = dict(GenreGraphImport.objects.get(pk=dataset.revision).mapping)
    mapping["LOCAL:dub"] = mapping["LOCAL:reggae"]
    with pytest.raises(GraphValidationError, match="rebind"):
        import_graph(payload, mapping, dataset.revision)
    with pytest.raises(GraphRevisionConflict):
        import_graph(payload)


def test_e02_invalid_graph_keeps_original(payload):
    dataset = import_graph(payload)
    changed = deepcopy(payload)
    changed["nodes"][0]["state"] = "global"
    mapping = GenreGraphImport.objects.get(pk=dataset.revision).mapping
    with pytest.raises(GraphValidationError):
        import_graph(changed, mapping, dataset.revision)
    assert reference_dataset().revision == dataset.revision


def test_e03_input_order_does_not_create_revision(payload):
    _locate(payload, "LOCAL:dub", _location("origin", "Q262", "P495", "P740"), _location("anchor", "Q28227", "a"))
    dataset = import_graph(payload)
    shuffled = deepcopy(payload)
    for node in shuffled["nodes"]:
        if "locations" in node:
            node["locations"].reverse()
            for location in node["locations"]:
                location["sources"].reverse()
    for field in ("nodes", "relations", "globalRoots"):
        shuffled[field].reverse()
    mapping = GenreGraphImport.objects.get(pk=dataset.revision).mapping
    replay = import_graph(shuffled, mapping, dataset.revision)
    assert replay.revision == dataset.revision
    assert replay.membership_revision == dataset.membership_revision
    assert GenreGraphImport.objects.count() == 1


def _location(kind, place_id, *sources):
    return {"kind": kind, "placeId": place_id, "sources": list(sources)}


def _locate(payload, identity, *locations):
    next(node for node in payload["nodes"] if node["id"] == identity)["locations"] = list(locations)


def _detail(identity):
    genre = Genre.objects.get(genre_graph_id=identity)
    response = APIClient().get(reverse("genre-detail", kwargs={"pk": genre.uuid}))
    assert response.status_code == 200
    return response.json()


def _replace_graph(payload, previous):
    mapping = GenreGraphImport.objects.get(pk=previous.revision).mapping
    return import_graph(_with_own_export(payload), mapping, previous.revision)


def test_locations_keep_origin_and_anchor_with_their_sources(payload):
    anchor = _location("anchor", "Q28227", "place_anchorings")
    origin = _location("origin", "Q262", "P495")
    other_origin = _location("origin", "Q1028", "P740", "P495")
    rai = "LOCAL:rai"
    payload["nodes"].append({"id": rai, "name": "Raï", "isOverview": False})
    payload["globalRoots"].append({**payload["globalRoots"][0], "nodeId": rai})
    _locate(payload, rai, origin, anchor, other_origin)
    dataset = import_graph(payload)
    stored = next(node for node in current_payload(dataset)["nodes"] if node["id"] == rai)
    expected = [anchor, {**other_origin, "sources": ["P495", "P740"]}, origin]
    assert stored["locations"] == expected
    assert _detail(rai)["locations"] == expected
    assert _detail("LOCAL:reggae")["locations"] == []


def _structure():
    genres = Genre.objects.order_by("genre_graph_id")
    return {
        "genres": list(genres.values_list("genre_graph_id", "tree_name", "parent___name", "root___name")),
        "parents": sorted(
            GenreClassificationParent.objects.values_list("child__genre_graph_id", "parent__genre_graph_id")
        ),
        "closures": sorted(
            GenreClosure.objects.values_list("ancestor__genre_graph_id", "scope", "descendant__genre_graph_id")
        ),
    }


def test_origin_of_a_global_genre_changes_nothing_else(payload):
    jazz = "LOCAL:jazz"
    payload["nodes"].append({"id": jazz, "name": "Jazz", "isOverview": False})
    payload["globalRoots"].append({**payload["globalRoots"][0], "nodeId": jazz})
    dataset = import_graph(payload)
    state = GenreGraph(payload).state(jazz)
    before = _structure()
    assert state == "global"
    _locate(payload, jazz, _location("origin", "Q30", "P495"))
    updated = _replace_graph(payload, dataset)
    assert updated.revision != dataset.revision
    assert GenreGraph(current_payload(updated)).state(jazz) == state
    assert _structure() == before
    assert _detail(jazz)["regions"] == []


def test_detail_regions_are_own_or_inherited_and_follow_the_graph(payload):
    _locate(payload, "LOCAL:french-reggae", _location("origin", "Q142", "P495"))
    dataset = import_graph(payload)
    france = Genre.objects.get(genre_graph_id="LOCAL:france")
    expected = {"uuid": str(france.uuid), "name": france.name}
    assert _detail("LOCAL:french-reggae")["regions"] == [{**expected, "isInherited": False}]
    assert _detail("LOCAL:french-reggae-child")["regions"] == [{**expected, "isInherited": True}]
    assert _detail("LOCAL:french-reggae")["locations"]
    assert _detail("LOCAL:french-reggae-child")["locations"] == []
    assert _detail("LOCAL:france")["regions"] == []
    assert _detail("LOCAL:reggae")["regions"] == []

    location = GenreLocation.objects.get()
    _locate(payload, "LOCAL:french-reggae", _location("origin", "Q142", "P740"))
    dataset = _replace_graph(payload, dataset)
    location.refresh_from_db()
    assert location.sources == ["P740"]

    # A graph without locations is accepted and clears the earlier rows.
    for node in payload["nodes"]:
        node.pop("locations", None)
    _replace_graph(payload, dataset)
    assert not GenreLocation.objects.exists()
    assert _detail("LOCAL:french-reggae")["locations"] == []


def test_genre_turned_global_keeps_locations_and_loses_regions(payload):
    origin = _location("origin", "Q142", "P495")
    _locate(payload, "LOCAL:breton-rock", origin)
    dataset = import_graph(payload)
    assert _detail("LOCAL:breton-rock")["regions"]
    payload["relations"] = [row for row in payload["relations"] if row["childId"] != "LOCAL:breton-rock"]
    payload["relations"].append(_relation("LOCAL:breton-rock", "LOCAL:reggae", "classification"))
    _replace_graph(with_derived_umbrellas(payload), dataset)
    detail = _detail("LOCAL:breton-rock")
    assert detail["regions"] == []
    assert detail["locations"] == [origin]


def test_merge_unites_locations_and_restore_brings_them_back(payload):
    payload = _homonyms(payload)
    first = _location("origin", "Q1", "P495")
    second = _location("origin", "Q2", "P495")
    _locate(payload, "LOCAL:jamaican-dub", first)
    _locate(payload, "LOCAL:french-dub", second)
    original = import_graph(payload)
    source = Genre.objects.get(genre_graph_id="LOCAL:jamaican-dub")
    target = Genre.objects.get(genre_graph_id="LOCAL:french-dub")
    service.merge_reference_genres(source=source, target=target, provenance=_retirement(None)["provenance"])
    assert _detail("LOCAL:french-dub")["locations"] == [first, second]
    assert not GenreLocation.objects.filter(genre=source).exists()
    restore_reference_graph(revision=original.revision, expected_revision=reference_dataset().revision)
    assert _detail("LOCAL:jamaican-dub")["locations"] == [first]
    assert _detail("LOCAL:french-dub")["locations"] == [second]


def test_e03_restore_updates_names_and_keeps_songs(payload):
    factory = ModelFixtureFactory(None)
    dub = factory.create_genre("Dub")
    song = factory.create_song("Assigned", dub)
    mapping = {node["id"]: None for node in payload["nodes"]}
    mapping["LOCAL:dub"] = str(dub.pk)
    original = import_graph(payload, mapping)
    move_song_genre(song, dub)
    mapping = GenreGraphImport.objects.get(pk=original.revision).mapping
    changed = deepcopy(payload)
    for node in changed["nodes"]:
        if node["id"] == "LOCAL:dub":
            node["name"] = "Renamed dub"
            node["displayParentId"] = "LOCAL:reggae"
    updated = import_graph(changed, mapping, original.revision)
    dub.refresh_from_db()
    assert dub.name == "Renamed dub"
    assert dub.parent_id is None
    restored = restore_reference_graph(revision=original.revision, expected_revision=updated.revision)
    dub.refresh_from_db()
    assert restored.revision != updated.revision
    assert current_payload(restored) == current_payload(original)
    assert dub.name == "Dub"
    assert dub.parent_id is None
    assert dub.root_id == dub.pk
    assert list(select_tracks(Song.objects.all(), node=_node("LOCAL:dub"))) == [song]
    with pytest.raises(GraphRevisionConflict):
        restore_reference_graph(revision=original.revision, expected_revision=updated.revision)


def test_e02_requires_singletons_and_matching_provenance(payload):
    CurationExport.objects.all().delete()
    with pytest.raises(GraphValidationError, match="singletons"):
        import_reference_graph(
            payload=payload, mapping={}, expected_revision=None, curation_exported_on=payload["curationExportedOn"]
        )
    record_graph_export(payload)
    record_export("2026-11-13T00:00:00Z", [root["nodeId"] for root in payload["globalRoots"]])
    with pytest.raises(GraphValidationError, match="provenance"):
        import_reference_graph(
            payload=payload, mapping={}, expected_revision=None, curation_exported_on="2026-11-13T00:00:00Z"
        )
    with pytest.raises(GraphValidationError, match="explicit identity mapping"):
        reference_dataset()


def test_e04_membership_tokens_prevent_lost_attribution_edits(payload):
    song = ModelFixtureFactory(None).create_song("Unknown", None)
    dataset = import_graph(payload)
    provenance = {"decisionId": "test", "source": "synthetic fixture", "rationale": "Explicit attribution"}
    updated = write_song_attributions(
        song_id=song.pk,
        attributions={"LOCAL:dub": [provenance]},
        expected_revision=dataset.revision,
        expected_membership_revision=dataset.membership_revision,
        expected_assignment_revision=assignment_revision(song.pk),
    )
    assert updated.membership_revision != dataset.membership_revision
    with pytest.raises(GraphRevisionConflict, match="memberships changed"):
        write_song_attributions(
            song_id=song.pk,
            attributions={},
            expected_revision=dataset.revision,
            expected_membership_revision=dataset.membership_revision,
            expected_assignment_revision=assignment_revision(song.pk),
        )
    assert list(select_tracks(Song.objects.all(), node=_node("LOCAL:dub"))) == [song]
    with pytest.raises(GraphValidationError, match="Evidence"):
        write_song_attributions(
            song_id=song.pk,
            attributions={"LOCAL:dub": [{}]},
            expected_revision=updated.revision,
            expected_membership_revision=updated.membership_revision,
            expected_assignment_revision=assignment_revision(song.pk),
        )
    assert reference_dataset().membership_revision == updated.membership_revision


def graph_client(role):
    client = APIClient()
    client.force_authenticate(user=PipelineUser(), token=Principal(role=role, email=None, sub=None))
    return client


def test_e01_graph_endpoint_round_trip_permissions_and_conflict(payload):
    record_graph_export(payload)
    url = reverse("reference-graph")
    body = {"graph": payload, "mapping": {node["id"]: None for node in payload["nodes"]}, "expectedRevision": None}
    assert APIClient().put(url, body, format="json").status_code == 401
    assert graph_client("viewer").put(url, body, format="json").status_code == 403
    assert graph_client("curator").put(url, body, format="json").status_code == 403
    response = graph_client("pipeline").put(url, body, format="json")
    assert response.status_code == 200, response.data
    loaded = APIClient().get(url)
    assert loaded.status_code == 200
    result = assert_response_matches_schema(loaded, url)
    assert result["revision"] == assert_response_matches_schema(response, url, "put")["revision"]
    assert result["graph"]["contractVersion"] == 9
    assert {node["id"] for node in result["graph"]["nodes"]} == set(body["mapping"])
    assert all(result["mapping"].values())
    assert graph_client("pipeline").put(url, body, format="json").status_code == 409
    body["expectedRevision"] = result["revision"]
    body["mapping"] = result["mapping"]
    assert graph_client("pipeline").put(url, body, format="json").json() == response.json()


def _relation(child, parent, kind):
    return {
        "childId": child,
        "parentId": parent,
        "type": kind,
        "provenance": {
            "decisionId": f"{kind}-{child}-{parent}",
            "source": "synthetic fixture",
            "rationale": f"Synthetic {kind} relation.",
        },
    }


@pytest.mark.parametrize(
    "child,parent,style",
    [
        ("LOCAL:french-reggae-child", "LOCAL:french-reggae", "classification"),
        ("LOCAL:french-reggae", "LOCAL:reggae", "expression"),
    ],
)
def test_historical_derivation_shares_a_style_pair_and_survives_replay(payload, child, parent, style):
    genre = ModelFixtureFactory(None).create_genre("Test genre", wikidata_id=child)
    song = ModelFixtureFactory(None).create_song("Derivation scope", genre)
    initial = import_graph(payload)
    move_song_genre(song, genre)
    parent_tracks = set(select_tracks(Song.objects.all(), node=_node(parent)).values_list("pk", flat=True))
    assert song.pk in parent_tracks
    payload["relations"].append(_relation(child, parent, "derivation"))
    dataset = import_graph(payload, revision=initial.revision)
    assert set(select_tracks(Song.objects.all(), node=_node(parent)).values_list("pk", flat=True)) == parent_tracks
    url = reverse("reference-graph")
    loaded = APIClient().get(url).json()
    assert {
        relation["type"]
        for relation in loaded["graph"]["relations"]
        if (relation["childId"], relation["parentId"]) == (child, parent)
    } == {style, "derivation"}
    assert import_graph(payload, revision=dataset.revision).revision == dataset.revision


@pytest.mark.parametrize(
    "child,kind,expected",
    [
        ("LOCAL:french-reggae", "expression", {"expression"}),
        ("LOCAL:country", "derivation", {"derivation"}),
        ("LOCAL:country", "influence", {"influence"}),
    ],
)
def test_graph_publication_and_restore_preserve_direct_relation_types(payload, child, kind, expected):
    parent = "LOCAL:reggae"
    genre = ModelFixtureFactory(None).create_genre("Test genre", wikidata_id=child)
    song = ModelFixtureFactory(None).create_song("Direct assignment", genre)
    if kind == "expression":
        payload["relations"] = [r for r in payload["relations"] if (r["childId"], r["parentId"]) != (child, parent)]
    initial = import_graph(payload)
    move_song_genre(song, genre)
    payload["relations"].append(_relation(child, parent, kind))
    url = reverse("reference-graph")
    body = {
        "graph": payload,
        "mapping": {node["id"]: None for node in payload["nodes"]},
        "expectedRevision": str(initial.revision),
    }
    response = graph_client("pipeline").put(url, body, format="json")
    assert response.status_code == 200, response.data
    published = response.json()["revision"]

    def assert_published_pair():
        loaded = APIClient().get(url).json()
        assert {
            relation["type"]
            for relation in loaded["graph"]["relations"]
            if (relation["childId"], relation["parentId"]) == (child, parent)
        } == expected
        assert select_tracks(Song.objects.filter(pk=song.pk), node=_node(parent)).exists() == ("expression" in expected)

    assert_published_pair()
    payload["relations"].pop()
    reverted = import_graph(payload, revision=reference_dataset().revision)
    response = graph_client("curator").post(
        reverse("reference-graph-restore"),
        {"revision": published, "expectedRevision": str(reverted.revision)},
        format="json",
    )
    assert response.status_code == 200, response.data
    assert_published_pair()


@pytest.mark.parametrize("operation", ["import", "restore"])
@pytest.mark.parametrize(
    "child,add_derivation",
    [
        ("LOCAL:country", True),
        ("LOCAL:reggae-fusion", True),
        ("LOCAL:french-reggae", True),
    ],
)
def test_graph_rejects_implied_influence_without_publication(payload, operation, child, add_derivation):
    import_graph(payload)
    payload["nodes"][0]["name"] += " (unpublished)"
    parent = "LOCAL:reggae"
    payload["relations"].insert(0, _relation(child, parent, "influence"))
    if add_derivation:
        payload["relations"].append(_relation(child, parent, "derivation"))
    url = reverse("reference-graph")
    reader = APIClient()
    before = reader.get(url).json()
    version = GenreTreeVersion.objects.get(pk=1).token
    if operation == "import":
        response = graph_client("pipeline").put(
            url, {"graph": payload, "mapping": before["mapping"], "expectedRevision": before["revision"]}, format="json"
        )
    else:
        # Simulate an incompatible archived payload while leaving the live revision intact.
        archived = GenreGraphRevision.objects.create(revision=uuid4(), dataset_id="grow", payload=payload)
        live_receipt = GenreGraphImport.objects.get(pk=before["revision"])
        GenreGraphImport.objects.create(
            revision=archived.revision,
            mapping=live_receipt.mapping,
            curation_exported_on=live_receipt.curation_exported_on,
        )
        response = graph_client("curator").post(
            reverse("reference-graph-restore"),
            {"revision": str(archived.revision), "expectedRevision": before["revision"]},
            format="json",
        )
    assert response.status_code == 400, response.data
    assert f"Influence is already implied by derivation: {child} -> {parent}" in response.json()["detail"]
    assert reader.get(url).json() == before
    assert (
        GenreGraphImport.objects.count() == GenreGraphRevision.objects.count() == (2 if operation == "restore" else 1)
    )
    assert GenreTreeVersion.objects.get(pk=1).token == version


def test_e01_attributions_endpoint_reduction_refinement_restore_and_permissions(payload):
    song = ModelFixtureFactory(None).create_song("Unknown", None)
    dataset = import_graph(payload)
    url = reverse("song-attributions", kwargs={"song_id": song.pk})
    original = APIClient().get(url)
    assert original.status_code == 200, original.data
    provenance = {"decisionId": "test", "source": "synthetic fixture", "rationale": "Explicit attribution"}
    body = {
        "expectedRevision": str(dataset.revision),
        "expectedMembershipRevision": str(dataset.membership_revision),
        "attributions": {"LOCAL:french-dub": [provenance]},
        "expectedAssignmentRevision": original.json()["assignmentRevision"],
    }
    assert graph_client("pipeline").put(url, body, format="json").status_code == 403
    curator = graph_client("curator")
    updated = curator.put(url, body, format="json")
    assert updated.status_code == 200, updated.data
    assert APIClient().get(url).json()["effectiveAttributions"] == ["LOCAL:french-dub"]
    assert not APIClient().get(url).json()["needsRefinement"]
    assert curator.put(url, body, format="json").status_code == 409
    archived = GenreGraphAttributionRevision.objects.get(track_id=song.pk, attributions={})
    restore_url = reverse("song-attributions-restore", kwargs={"song_id": song.pk})
    restore_body = {
        "revision": str(archived.revision),
        "expectedAssignmentRevision": updated.json()["assignmentRevision"],
        "expectedRevision": updated.json()["revision"],
        "expectedMembershipRevision": updated.json()["membershipRevision"],
    }
    restored = curator.post(restore_url, restore_body, format="json")
    assert restored.status_code == 200, restored.data
    assert APIClient().get(url).json()["attributions"] == {}


def test_assignment_api_preserves_evidence_and_checks_each_reviewed_token(payload):
    song = ModelFixtureFactory(None).create_song("Multiple evidence", None)
    import_graph(payload)
    url = reverse("song-attributions", kwargs={"song_id": song.pk})
    reader = APIClient()
    curator = graph_client("curator")
    original = reader.get(url).json()
    evidence = [
        {"decisionId": decision, "source": "synthetic fixture", "rationale": "Independent positive evidence"}
        for decision in ("second", "first")
    ]

    def body(snapshot, attributions):
        return {
            "expectedRevision": snapshot["revision"],
            "expectedMembershipRevision": snapshot["membershipRevision"],
            "expectedAssignmentRevision": snapshot["assignmentRevision"],
            "attributions": attributions,
        }

    response = curator.put(url, body(original, {"LOCAL:french-dub": evidence}), format="json")
    assert response.status_code == 200, response.data
    written = reader.get(url).json()
    assert written["attributions"] == {"LOCAL:french-dub": list(reversed(evidence))}
    assert written["assignmentRevision"] != original["assignmentRevision"]
    history_count = GenreGraphAttributionRevision.objects.count()
    # Evidence order is not an edit, so retrying the complete reviewed set is idempotent.
    response = curator.put(url, body(written, {"LOCAL:french-dub": evidence}), format="json")
    assert response.status_code == 200, response.data
    assert reader.get(url).json() == written
    assert GenreGraphAttributionRevision.objects.count() == history_count

    stale_assignment = body(written, {})
    stale_assignment["expectedAssignmentRevision"] = original["assignmentRevision"]
    assert curator.put(url, stale_assignment, format="json").status_code == 409
    stale_population = body(written, {})
    stale_population["expectedMembershipRevision"] = original["membershipRevision"]
    assert curator.put(url, stale_population, format="json").status_code == 409
    conflicting = deepcopy(evidence)
    conflicting[0]["rationale"] = "Changed content for a permanent decision"
    assert curator.put(url, body(written, {"LOCAL:french-dub": conflicting}), format="json").status_code == 400
    assert reader.get(url).json() == written
    assert GenreGraphAttributionRevision.objects.count() == history_count

    response = curator.put(url, body(written, {}), format="json")
    assert response.status_code == 200, response.data
    cleared = reader.get(url).json()
    assert cleared["attributions"] == {}
    assert cleared["assignmentRevision"] != written["assignmentRevision"]
    assert curator.put(url, body(original, {"LOCAL:french-dub": evidence}), format="json").status_code == 409
    restored = curator.post(
        reverse("song-attributions-restore", kwargs={"song_id": song.pk}),
        {**body(cleared, {}), "revision": written["assignmentRevision"]},
        format="json",
    )
    assert restored.status_code == 200, restored.data
    assert reader.get(url).json()["attributions"] == written["attributions"]


@pytest.mark.parametrize("operation", ["write", "restore"])
def test_song_assignment_rejects_multiple_direct_genres_without_mutation(payload, operation):
    song = ModelFixtureFactory(None).create_song("Single genre", None)
    dataset = import_graph(payload)
    url = reverse("song-attributions", kwargs={"song_id": song.pk})
    original = APIClient().get(url).json()
    evidence = {"decisionId": "invalid-multiple", "source": "fixture", "rationale": "Two direct genres"}
    attributions = {"LOCAL:dub": [evidence], "LOCAL:french-dub": [evidence]}
    body = {
        "expectedRevision": original["revision"],
        "expectedMembershipRevision": original["membershipRevision"],
        "expectedAssignmentRevision": original["assignmentRevision"],
    }
    if operation == "restore":
        archived = GenreGraphAttributionRevision.objects.create(
            dataset=dataset,
            track_id=song.pk,
            revision=uuid4(),
            graph_revision=dataset.revision,
            attributions=attributions,
        )
        body["revision"] = str(archived.revision)
        url = reverse("song-attributions-restore", kwargs={"song_id": song.pk})
    else:
        body["attributions"] = attributions
    history_count = GenreGraphAttributionRevision.objects.count()
    response = getattr(graph_client("curator"), "post" if operation == "restore" else "put")(url, body, format="json")
    assert response.status_code == 400, response.data
    assert "at most one" in str(response.data)
    assert APIClient().get(reverse("song-attributions", kwargs={"song_id": song.pk})).json() == original
    assert GenreGraphAttributionRevision.objects.count() == history_count
    assert not GenreGraphAttribution.objects.filter(track=song).exists()


@pytest.mark.parametrize(
    "scope,expected",
    [
        ("global", {"style"}),
        ("restricted", {"style"}),
        ("regional", {"scoped", "overlap", "exited"}),
        ("expressions", {"scoped", "overlap", "exited"}),
        ("all", {"style", "scoped", "overlap", "exited"}),
        ("extended", {"style", "scoped", "overlap", "exited"}),
    ],
)
def test_song_filter_uses_semantic_memberships_without_display_edges(payload, scope, expected):

    factory = ModelFixtureFactory(None)
    songs = {name: factory.create_song(name, None) for name in ("style", "scoped", "overlap", "exited", "unknown")}
    dataset = import_graph(payload)
    provenance = {"decisionId": "test", "source": "fixture", "rationale": "Explicit test assignment"}
    for name, identities in {
        "style": ["LOCAL:dub"],
        "exited": ["LOCAL:french-reggae"],
        "scoped": ["LOCAL:french-dub"],
        "overlap": ["LOCAL:french-dub"],
    }.items():
        dataset = write_song_attributions(
            song_id=songs[name].pk,
            attributions={identity: [provenance] for identity in identities},
            expected_revision=dataset.revision,
            expected_membership_revision=dataset.membership_revision,
            expected_assignment_revision=assignment_revision(songs[name].pk),
        )
    genre = Genre.objects.get(graph_node__identity="LOCAL:reggae")
    selected = SongFilterSet({"genre": str(genre.pk), "subgenres": scope}, queryset=Song.objects.all()).qs
    assert set(selected.values_list("title", flat=True)) == expected
    assert selected.count() == len(expected)


def test_song_selection_requires_graph_and_identity_mapping(payload):

    genre = ModelFixtureFactory(None).create_genre("Unmapped")
    with pytest.raises(ValidationError, match="explicit identity mapping"):
        select_songs(Song.objects.all(), genre_id=genre.pk, coverage=CriteriaCoverage.ONLY)
    import_graph(
        payload, {node["id"]: str(genre.pk) if node["id"] == "LOCAL:dub" else None for node in payload["nodes"]}
    )
    with pytest.raises(IntegrityError, match="Permanent graph binding"), transaction.atomic():
        Genre.objects.filter(pk=genre.pk).update(graph_node=None)
    assert not select_songs(Song.objects.all(), genre_id=genre.pk, coverage=CriteriaCoverage.ONLY).exists()


def test_pre_contract_4_dataset_requires_reimport_before_graph_selection(payload):
    dataset = import_graph(payload)
    GenreGraphDataset.objects.filter(pk=dataset.pk).update(contract_version=3)
    genre = Genre.objects.get(graph_node__identity="LOCAL:reggae")
    with pytest.raises(ValidationError, match="re-import required"):
        select_songs(Song.objects.all(), genre_id=genre.pk, coverage=CriteriaCoverage.AND_DESCENDANTS)
    response = APIClient().get(reverse("reference-graph"))
    assert response.status_code == 400
    assert "re-import required" in response.json()["detail"]
    for route in ("song-selection", "genre-selection-counts"):
        response = APIClient().get(reverse(route), {"genre": "genreless"})
        assert response.status_code == 400
        assert "re-import required" in response.content.decode()


def test_song_list_keeps_unassigned_and_unplayable_songs(payload):
    factory = ModelFixtureFactory(None)
    songs = [factory.create_song(f"Unassigned {index}", None, youtube_video_id=None) for index in range(2)]
    dataset = import_graph(payload)
    response = APIClient().get(reverse("song-list") + "?with_total=false&page=1")
    assert response.status_code == 200, response.content
    assert {row["uuid"] for row in response.json()["results"]} == {str(song.pk) for song in songs}
    assert response["X-Genre-Membership-Revision"] == str(dataset.membership_revision)


def test_song_list_and_cursor_include_graph_only_assignments(payload):
    factory = ModelFixtureFactory(None)
    songs = [factory.create_song(f"Graph song {index}", None) for index in range(3)]
    dataset = import_graph(payload)
    provenance = {"decisionId": "test", "source": "fixture", "rationale": "Graph-only attribution"}
    for song in songs:
        dataset = write_song_attributions(
            song_id=song.pk,
            attributions={"LOCAL:french-dub": [provenance]},
            expected_revision=dataset.revision,
            expected_membership_revision=dataset.membership_revision,
            expected_assignment_revision=assignment_revision(song.pk),
        )
    genre = Genre.objects.get(graph_node__identity="LOCAL:france")
    client = APIClient()
    url = reverse("song-list") + f"?genre={genre.pk}&pagination=cursor&page_size=1"
    seen = []
    while url:
        response = client.get(url)
        assert response.status_code == 200, response.data
        assert response["X-Genre-Graph-Revision"] == str(dataset.revision)
        assert response["X-Genre-Membership-Revision"] == str(dataset.membership_revision)
        body = response.json()
        seen.extend(row["uuid"] for row in body["results"])
        url = body["next"]
    assert seen == sorted(str(song.pk) for song in songs)


def test_graph_import_preserves_existing_pop_child(payload):
    factory = ModelFixtureFactory(None)
    parent = factory.create_genre("Reggae")
    child = factory.create_genre("Dub", parent=parent)
    Genre.objects.filter(pk=child.pk).update(side="pop")
    song = factory.create_song("Existing song", child)
    mapping = {node["id"]: None for node in payload["nodes"]}
    mapping.update({"LOCAL:reggae": str(parent.pk), "LOCAL:dub": str(child.pk)})
    graph = deepcopy(payload)
    next(node for node in graph["nodes"] if node["id"] == "LOCAL:dub")["displayParentId"] = "LOCAL:reggae"
    import_graph(graph, mapping)
    move_song_genre(song, child)
    child.refresh_from_db()
    assert child.side == "pop"
    assert child.parent_id is None
    assert child.root_id == child.pk
    assert list(select_tracks(Song.objects.all(), node=_node("LOCAL:dub"))) == [song]


def _node(identity):
    return GenreGraphNode.objects.get(dataset_id="grow", identity=identity)


def _global_root(identity):
    return {
        "nodeId": identity,
        "provenance": {"decisionId": f"root-{identity}", "source": "test", "rationale": "Synthetic canonical root."},
    }


def _without_identity(payload, identity, exported_on=None):
    changed = deepcopy(payload)
    changed["nodes"] = [node for node in changed["nodes"] if node["id"] != identity]
    changed["relations"] = [row for row in changed["relations"] if identity not in (row["childId"], row["parentId"])]
    changed["globalRoots"] = [row for row in changed["globalRoots"] if row["nodeId"] != identity]
    if exported_on is not None:
        # A live export is already recorded in full: recording the graph's own export would overwrite its snapshot.
        changed["curationExportedOn"] = exported_on
        return changed
    return _with_own_export(changed)


def _with_own_export(changed):
    """A graph with other roots comes from another export; reusing the date would overwrite the original's snapshot."""
    changed["curationExportedOn"] = (parse_datetime(changed["curationExportedOn"]) + timedelta(days=1)).isoformat()
    record_graph_export(changed)
    return changed


def _retirement(target):
    return {
        "target": target,
        "provenance": {
            "decisionId": "retire-fixture",
            "source": "fixture",
            "rationale": "Explicit synthetic retirement",
        },
    }


@pytest.mark.parametrize("target", [None, "LOCAL:dub", "LOCAL:reggae"])
def test_retirement_snapshots_and_reactivation_preserve_duplicate_label_uuid(payload, target):
    original = import_graph(payload)
    retired = Genre.objects.get(genre_graph_id="LOCAL:french-dub")
    retained = Genre.objects.get(genre_graph_id="LOCAL:dub")
    song = ModelFixtureFactory(None).create_song("Retired expression", None)
    provenance = {"decisionId": "assign", "source": "fixture", "rationale": "Direct regional expression"}
    assigned = write_song_attributions(
        song_id=song.pk,
        attributions={"LOCAL:french-dub": [provenance]},
        expected_revision=original.revision,
        expected_membership_revision=original.membership_revision,
        expected_assignment_revision=assignment_revision(song.pk),
    )
    untouched = ModelFixtureFactory(None).create_song("Unaffected", None)
    changed = _without_identity(payload, "LOCAL:french-dub")
    mapping = dict(GenreGraphImport.objects.get(pk=original.revision).mapping)
    del mapping["LOCAL:french-dub"]
    updated = import_reference_graph(
        payload=changed,
        mapping=mapping,
        expected_revision=assigned.revision,
        curation_exported_on=changed["curationExportedOn"],
        retirements={"LOCAL:french-dub": _retirement(target)},
    )
    expected_attributions = {target: [provenance, _retirement(target)["provenance"]]} if target else {}
    assert assignment_snapshot(dataset=updated, track_id=song.pk) == expected_attributions
    assert GenreGraphAttributionRevision.objects.get(revision=assignment_revision(song.pk)).attributions == (
        expected_attributions
    )
    retired.refresh_from_db()
    assert retired.graph_node_id is not None
    assert not retired.graph_node.is_active
    assert retired.genre_graph_id == "LOCAL:french-dub"
    assert Genre.objects.get(pk=retained.pk).name == retired.name == "Dub"
    expected = {target} if target else set()
    assert set(song.graph_attributions.values_list("node__identity", flat=True)) == expected
    song.refresh_from_db()
    expected_genre = mapping[target] if target else None
    assert (str(song.membership_genre_id) if song.membership_genre_id else None) == expected_genre
    assert Song.objects.get(pk=untouched.pk).membership_genre_id is None
    assert derived_song_genres() == {song.pk: song.membership_genre_id, untouched.pk: None}
    assert verify_catalogue_counts()["catalogue"].valid
    snapshot = GenreGraphAttributionRevision.objects.filter(
        track_id=song.pk, attributions__has_key="LOCAL:french-dub"
    ).latest("created_at")
    assert snapshot.attributions == {"LOCAL:french-dub": [provenance]}
    restored = restore_reference_graph(revision=original.revision, expected_revision=updated.revision)
    retired.refresh_from_db()
    assert retired.graph_node.identity == "LOCAL:french-dub"
    assert Genre.objects.get(genre_graph_id="LOCAL:french-dub").pk == retired.pk
    restore_song_attributions(
        song_id=song.pk,
        revision=snapshot.revision,
        expected_revision=restored.revision,
        expected_membership_revision=restored.membership_revision,
        expected_assignment_revision=assignment_revision(song.pk),
    )
    assert assignment_snapshot(dataset=reference_dataset(), track_id=song.pk) == snapshot.attributions
    assert Song.objects.filter(pk=song.pk).exists()


@pytest.mark.parametrize(
    "decisions",
    [{}, {"LOCAL:french-dub": {"target": None}}, {"LOCAL:french-dub": _retirement("LOCAL:missing")}],
)
def test_retirement_requires_complete_valid_decisions_atomically(payload, decisions):
    original = import_graph(payload)
    changed = _without_identity(payload, "LOCAL:french-dub")
    mapping = dict(GenreGraphImport.objects.get(pk=original.revision).mapping)
    del mapping["LOCAL:french-dub"]
    with pytest.raises(GraphValidationError):
        import_reference_graph(
            payload=changed,
            mapping=mapping,
            expected_revision=original.revision,
            curation_exported_on=changed["curationExportedOn"],
            retirements=decisions,
        )
    assert reference_dataset().revision == original.revision
    assert Genre.objects.get(genre_graph_id="LOCAL:french-dub").graph_node_id is not None
    assert GenreGraphImport.objects.count() == 1


OVERVIEW_REPLACEMENT_RATIONALE = "unique Wikidata overview anchored on the same geographic entity"


def _overview_replacement(identity, target, **overrides):
    provenance = {
        "decisionId": f"gold:overview-replacement:v1:{identity}:{target}",
        "source": "gold",
        "rationale": OVERVIEW_REPLACEMENT_RATIONALE,
    }
    return {"target": target, "provenance": {**provenance, **overrides}}


def test_valid_overview_replacement_is_accepted_and_recorded(payload):
    updated = _replace(_replacement_case(payload))

    assert GenreGraphImport.objects.get(pk=updated.revision).retirements == {
        SOURCE: _overview_replacement(SOURCE, TARGET)
    }


# A generated regional overview, and the Wikidata overview the replacement targets.
SOURCE = "LOCAL:region-france"
TARGET = "Q900001"
TARGET_NAME = "Music of Reggae"


@pytest.mark.parametrize(
    "decision",
    [
        _overview_replacement(SOURCE, None),
        _overview_replacement(SOURCE, TARGET, decisionId=f"gold:overview-replacement:v2:{SOURCE}:{TARGET}"),
        _overview_replacement(SOURCE, TARGET, decisionId=f"gold:overview-replacement:v1:{SOURCE}:LOCAL:dub"),
        _overview_replacement(SOURCE, TARGET, source="pipelines"),
        _overview_replacement(SOURCE, TARGET, rationale="chosen by hand"),
    ],
)
def test_overview_replacement_namespace_rejects_any_inconsistent_decision_atomically(payload, decision):
    case = _replacement_case(payload)

    _assert_refused_atomically(case, "Overview replacement", decision=decision)
    assert Genre.objects.get(genre_graph_id=SOURCE).graph_node_id is not None


def _with_overview_pair(payload, source, source_is_overview, target, target_is_overview):
    """Adds the retired source and the target as leaves, unless the fixture already names them, so that each case
    varies only the overview flags it checks."""
    changed = deepcopy(payload)
    known = {node["id"] for node in changed["nodes"]}
    for identity, name, is_overview in (
        (source, "Music of France", source_is_overview),
        (target, TARGET_NAME, target_is_overview),
    ):
        if identity not in known:
            changed["nodes"].append({"id": identity, "name": name, "isOverview": is_overview, "isUmbrella": False})
            if not is_overview:
                # A regional genre needs a region or a global root; an overview is its own region.
                changed["relations"].append(
                    {
                        "childId": identity,
                        "parentId": "LOCAL:france",
                        "type": "classification",
                        "provenance": {
                            "decisionId": f"classification-{identity}-france",
                            "source": "test",
                            "rationale": "Synthetic acceptance fixture; no production taxonomy decision.",
                        },
                    }
                )
    return _with_own_export(changed)


def _replacement_case(
    payload, before=lambda: None, target=TARGET, source=SOURCE, source_is_overview=True, target_is_overview=True
):
    """Records the live export, full snapshot included, of a curation holding `before`'s rows, then the graph without
    the source decided on that export. Mutating the curation afterwards is what the comparison must catch."""
    payload = _with_overview_pair(payload, source, source_is_overview, target, target_is_overview)
    original = import_graph(payload)
    nodes = {node["id"]: node for node in payload["nodes"]}
    # The migrations seed the live curation, whose roots the export would name instead of the graph's: each case
    # starts from an empty curation and writes only its own rows.
    CurationEntry.objects.filter().delete()
    GenreEdgeRule.objects.filter().delete()
    # The fixture's global root is declared too, as an ordinary genre.
    for identity in dict.fromkeys(("LOCAL:reggae", target)):
        CurationEntry.objects.create(
            list_name="genre_additions",
            key=identity,
            values={
                "item_id": identity,
                "is_overview": nodes[identity]["isOverview"],
                "label": nodes[identity]["name"],
                "decision_id": f"add-{identity}",
                "decision_source": "gold",
            },
            reason="test",
        )
    CurationEntry.objects.create(
        list_name="global_roots",
        key="LOCAL:reggae",
        values={"decision_id": "reggae-canonical-root", "decision_source": "fixture"},
        reason="Synthetic canonical root.",
    )
    before()
    response = graph_client("pipeline").get(reverse("curation-export"))
    assert response.status_code == 200, response.content
    exported_on = response.json()["exported_on"]
    changed = _without_identity(payload, source, exported_on)
    mapping = dict(GenreGraphImport.objects.get(pk=original.revision).mapping)
    del mapping[source]
    return SimpleNamespace(original=original, changed=changed, mapping=mapping, source=source, target=target)


def _replace(case, decision=None):
    return import_reference_graph(
        payload=case.changed,
        mapping=case.mapping,
        expected_revision=case.original.revision,
        curation_exported_on=case.changed["curationExportedOn"],
        retirements={case.source: decision or _overview_replacement(case.source, case.target)},
    )


def _assert_refused_atomically(case, match, decision=None):
    with pytest.raises(GraphValidationError, match=match):
        _replace(case, decision)
    assert reference_dataset().revision == case.original.revision


def _stored_overview_parent(item_id, overview_id, reason):
    """A stored assert under an overview: `bulk_create` skips the manager, which now refuses new ones."""
    GenreEdgeRule.objects.bulk_create(
        [
            GenreEdgeRule(
                relation="classification", item_id=item_id, target_item_id=overview_id, action="assert", reason=reason
            )
        ]
    )


def test_overview_replacement_refused_when_an_incident_edge_appears_after_the_export(payload):
    def before():
        # An edge may name a LOCAL item only once genre_additions declares it.
        CurationEntry.objects.create(
            list_name="genre_additions",
            key=SOURCE,
            values={
                "item_id": SOURCE,
                "is_overview": True,
                "label": "Music of France",
                "decision_id": "add-source",
                "decision_source": "gold",
            },
            reason="test",
        )
        # A declared addition needs a placement: its parent edge keeps the export valid.
        _stored_overview_parent(SOURCE, TARGET, "test")

    case = _replacement_case(payload, before)
    # An overview is only ever a classification end, so the edge that appears after the export is a classification.
    _stored_overview_parent("Q8", SOURCE, "test")

    _assert_refused_atomically(case, rf"{SOURCE} -> {TARGET} refused: edges")


def test_overview_replacement_refused_when_a_source_rule_is_removed_after_the_export(payload):
    def before():
        CurationEntry.objects.create(list_name="theme_genres", key=SOURCE, values={}, reason="test")

    case = _replacement_case(payload, before)
    CurationEntry.objects.filter(list_name="theme_genres", key=SOURCE).delete()

    _assert_refused_atomically(case, rf"{SOURCE} -> {TARGET} refused: theme_genres '{SOURCE}'")


def test_overview_replacement_refused_when_the_target_position_changes_after_the_export(payload):
    key = f"{TARGET}\t00000000-0000-4000-8000-00000000000a"

    def before():
        CurationEntry.objects.create(list_name="essential_songs", key=key, values={"position": 1}, reason="test")

    case = _replacement_case(payload, before)
    CurationEntry.objects.filter(list_name="essential_songs", key=key).update(values={"position": 2})

    _assert_refused_atomically(case, rf"{SOURCE} -> {TARGET} refused: essential_songs")


def test_overview_replacement_refused_when_an_alias_is_recreated_with_the_same_content(payload):
    def alias():
        return CurationEntry(
            list_name="genre_alias",
            key="French dub",
            values={"wikidata_genre_name": "French dub", "target_item_id": SOURCE},
            reason="test",
        )

    def before():
        alias().save()

    case = _replacement_case(payload, before)
    CurationEntry.objects.filter(list_name="genre_alias", key="French dub").delete()
    alias().save()

    _assert_refused_atomically(case, rf"{SOURCE} -> {TARGET} refused: genre_alias 'French dub'")


def test_overview_replacement_accepts_an_unrelated_edit_after_the_export(payload):
    case = _replacement_case(payload)
    CurationEntry.objects.create(list_name="theme_genres", key="LOCAL:jamaica", values={}, reason="test")

    updated = _replace(case)

    assert GenreGraphImport.objects.get(pk=updated.revision).retirements == {
        SOURCE: _overview_replacement(SOURCE, TARGET)
    }


def test_overview_replacement_accepts_a_place_redirect_published_after_the_export(payload):
    def before():
        CurationEntry.objects.create(list_name="genre_origins", key=f"{TARGET}\tQ1", values={}, reason="test")

    case = _replacement_case(payload, before)
    PlaceRedirect.objects.create(old_id="Q1", place_id="Q142", reason="merged upstream")

    updated = _replace(case)

    assert updated.revision != case.original.revision


def _referenced_by_source():
    """Curation naming the source in the lists the transfer moves: a song's genre and its edges. The source is declared
    as an overview, as the pipeline declares a regional one."""

    def before():
        factory = ModelFixtureFactory(None)
        for mbid in (
            "00000000-0000-4000-8000-00000000000a",
            "00000000-0000-4000-8000-00000000000b",
            "00000000-0000-4000-8000-00000000000c",
        ):
            factory.create_song(f"Song {mbid}", None, musicbrainz_recording_id=mbid)
        CurationEntry.objects.create(
            list_name="genre_additions",
            key=SOURCE,
            values={
                "item_id": SOURCE,
                "is_overview": True,
                "label": "music of French dub",
                "decision_id": "add-source",
                "decision_source": "gold",
            },
            reason="test",
        )
        CurationEntry.objects.create(
            list_name="song_genre",
            key="00000000-0000-4000-8000-00000000000a",
            values={"genre_item_id": SOURCE, "decision_id": "song-a", "decision_source": "fixture"},
            reason="test",
        )
        # An overview is only ever a classification end. Q7 is a child of both: the target's own rule must win over
        # the one projected from the source. Q8 is a child of the source alone and moves onto the target.
        _stored_overview_parent("Q7", TARGET, "target")
        _stored_overview_parent("Q7", SOURCE, "source")
        _stored_overview_parent("Q8", SOURCE, "child")

    return before


def _essential(item_id):
    entries = CurationEntry.objects.filter(list_name="essential_songs", key__startswith=f"{item_id}\t")
    return [
        (entry.key.split("\t")[1], int(entry.values["position"]))
        for entry in sorted(entries, key=lambda entry: int(entry.values["position"]))
    ]


def test_overview_replacement_moves_song_genres_and_edges_onto_the_target(payload):
    case = _replacement_case(payload, _referenced_by_source())

    _replace(case)

    assert (
        CurationEntry.objects.get(list_name="song_genre", key="00000000-0000-4000-8000-00000000000a").values[
            "genre_item_id"
        ]
        == TARGET
    )
    assert set(GenreEdgeRule.objects.filter().values_list("relation", "item_id", "target_item_id", "reason")) == {
        ("classification", "Q7", TARGET, "target"),
        ("classification", "Q8", TARGET, "child"),
    }


def test_overview_replacement_repoints_its_genre_alias_to_the_target_name(payload):
    # No alias catalogue is published: the target is new to the graph, so its name comes from the incoming graph.
    def before():
        CurationEntry.objects.create(
            list_name="genre_alias",
            key="French dub",
            values={"wikidata_genre_name": "French dub", "target_item_id": SOURCE},
            reason="test",
        )

    case = _replacement_case(payload, before)

    _replace(case)

    assert CurationEntry.objects.get(list_name="genre_alias", key="French dub").values == {
        "wikidata_genre_name": TARGET_NAME,
        "target_item_id": TARGET,
    }


def test_overview_replacement_rolls_back_its_transfer_when_the_import_fails(payload, monkeypatch):
    case = _replacement_case(payload, _referenced_by_source())
    before_edges = set(GenreEdgeRule.objects.values_list("relation", "item_id", "target_item_id", "reason"))

    def fail_replacement(**kwargs):
        raise RuntimeError("Injected failure after the transfer")

    monkeypatch.setattr(service, "replace_validated_graph", fail_replacement)
    with pytest.raises(RuntimeError, match="Injected failure"):
        _replace(case)
    assert (
        CurationEntry.objects.get(list_name="song_genre", key="00000000-0000-4000-8000-00000000000a").values[
            "genre_item_id"
        ]
        == SOURCE
    )
    assert set(GenreEdgeRule.objects.values_list("relation", "item_id", "target_item_id", "reason")) == before_edges


def test_overview_replacement_refuses_a_local_target(payload):
    case = _replacement_case(payload, target="LOCAL:reggae")

    _assert_refused_atomically(case, "must target a Wikidata genre")


@pytest.mark.parametrize(
    ("case_options", "match"),
    [
        ({"source": "LOCAL:french-dub"}, "must retire a generated regional overview"),
        ({"source": "LOCAL:region-reggae", "source_is_overview": False}, "must retire a generated regional overview"),
        ({"target": "Q900002", "target_is_overview": False}, "must target a Wikidata overview"),
    ],
)
def test_overview_replacement_refuses_an_ordinary_source_or_target(payload, case_options, match):
    case = _replacement_case(payload, **case_options)

    _assert_refused_atomically(case, match)


def test_overview_transfer_orders_essential_songs_on_a_wikidata_target(payload):
    CurationEntry.objects.filter().delete()
    GenreEdgeRule.objects.filter().delete()
    for item_id, mbid, position in (
        (SOURCE, "00000000-0000-4000-8000-00000000000a", 1),
        (SOURCE, "00000000-0000-4000-8000-00000000000c", 2),
        ("Q42", "00000000-0000-4000-8000-00000000000b", 1),
        ("Q42", "00000000-0000-4000-8000-00000000000a", 2),
    ):
        CurationEntry.objects.create(
            list_name="essential_songs",
            key=f"{item_id}\t{mbid}",
            values={"position": position},
            reason="test",
        )

    with transaction.atomic():
        assert apply_overview_transfers({SOURCE: "Q42"}, {"Q42": "Music of Q42"}) == {"Q42"}

    assert _essential("Q42") == [
        ("00000000-0000-4000-8000-00000000000b", 1),
        ("00000000-0000-4000-8000-00000000000a", 2),
        ("00000000-0000-4000-8000-00000000000c", 3),
    ]
    assert _essential(SOURCE) == []


@pytest.mark.parametrize("target_is_stored_genre", [False, True])
def test_overview_transfer_moves_a_nested_overview_onto_its_target(target_is_stored_genre):
    CurationEntry.objects.filter().delete()
    GenreEdgeRule.objects.filter().delete()
    source, target, parent = "Q900101", "Q900102", "Q900103"
    for item_id in (source, parent):
        CurationEntry.objects.create(
            list_name="regional_overview_types",
            key=item_id,
            values={"decision_id": f"o-{item_id}", "decision_source": "gold", "overview_type": "current"},
            reason="test",
        )
    _stored_overview_parent(source, parent, "test")
    if target_is_stored_genre:
        CurationEntry.objects.create(
            list_name="global_roots",
            key=target,
            values={"decision_id": "r-target", "decision_source": "gold"},
            reason="test",
        )

    with transaction.atomic():
        apply_overview_transfers({source: target}, {target: "Music of Reggae"})

    assert GenreEdgeRule.objects.get().item_id == target


def test_overview_transfer_refuses_an_edge_the_rule_set_rejects():
    CurationEntry.objects.filter().delete()
    GenreEdgeRule.objects.filter().delete()
    source, target, other = "Q900101", "Q900102", "Q900103"
    for item_id in (source, target, other):
        CurationEntry.objects.create(
            list_name="regional_overview_types",
            key=item_id,
            values={"decision_id": f"o-{item_id}", "decision_source": "gold", "overview_type": "current"},
            reason="test",
        )
    for item_id, parent_id in ((other, source), (target, other)):
        _stored_overview_parent(item_id, parent_id, "test")

    with pytest.raises(GraphValidationError, match=f"{source} -> {target} refused: "), transaction.atomic():
        apply_overview_transfers({source: target}, {target: "Music of Reggae"})


def _materialized_essential_songs(identity):
    links = GenreEssentialSong.objects.filter(genre__genre_graph_id=identity).select_related("song")
    return [(str(link.song.musicbrainz_recording_id), link.position) for link in links.order_by("position")]


def test_overview_replacement_hands_essential_songs_to_a_target_the_graph_binds(payload):
    mbids = ("00000000-0000-4000-8000-00000000000a", "00000000-0000-4000-8000-00000000000c")

    def before():
        factory = ModelFixtureFactory(None)
        for mbid in mbids:
            factory.create_song(f"Song {mbid}", None, musicbrainz_recording_id=mbid)
        for position, mbid in enumerate(mbids, start=1):
            CurationEntry.objects.create(
                list_name="essential_songs",
                key=f"{SOURCE}\t{mbid}",
                values={"position": position},
                reason="test",
            )

    case = _replacement_case(payload, before)
    assert Genre.objects.get(genre_graph_id=TARGET).wikidata_id == TARGET

    _replace(case)

    assert _materialized_essential_songs(TARGET) == [(mbid, position) for position, mbid in enumerate(mbids, 1)]
    assert _materialized_essential_songs(SOURCE) == []


def _set_essential_songs_as_admin(identity, mbids):
    actor = User.objects.create_user(username="curator")
    UserProfile.objects.create(user=actor, pseudo="curator")
    factory = ModelFixtureFactory(None)
    songs = [factory.create_song(f"Song {mbid}", None, musicbrainz_recording_id=mbid) for mbid in mbids]
    Genre.objects.update_instance(Genre.objects.get(genre_graph_id=identity), actor=actor, essential_songs=songs)


def test_overview_replacement_keeps_the_essential_songs_an_admin_set(payload):
    mbids = ("00000000-0000-4000-8000-00000000000c", "00000000-0000-4000-8000-00000000000a")
    case = _replacement_case(payload, lambda: _set_essential_songs_as_admin(SOURCE, mbids))

    _replace(case)

    assert _materialized_essential_songs(TARGET) == [(mbids[0], 1), (mbids[1], 2)]
    assert _materialized_essential_songs(SOURCE) == []


@pytest.mark.parametrize(
    "action, changed, unlinked",
    [("replace", False, False), ("remove", False, False), ("replace", True, False), ("replace", False, True)],
)
def test_curated_overview_retirement_only_moves_essential_songs_for_unchanged_replacement(
    payload, action, changed, unlinked
):
    a, b, c = (f"00000000-0000-4000-8000-00000000000{suffix}" for suffix in "abc")
    list_name = "synthetic_overview_resolutions"

    def before():
        actor = User.objects.create_user(username="curator")
        UserProfile.objects.create(user=actor, pseudo="curator")
        factory = ModelFixtureFactory(None)
        songs = {mbid: factory.create_song(f"Song {mbid}", None, musicbrainz_recording_id=mbid) for mbid in (a, b, c)}
        for identity, mbids in ((SOURCE, (a, c)), (TARGET, (b,))):
            Genre.objects.update_instance(
                Genre.objects.get(genre_graph_id=identity), actor=actor, essential_songs=[songs[mbid] for mbid in mbids]
            )
        if unlinked:
            CurationEntry.objects.filter(list_name="essential_songs", key__startswith=f"{SOURCE}\t").delete()
        CurationEntry.objects.bulk_create(
            [
                CurationEntry(
                    list_name=list_name,
                    key=SOURCE,
                    values={"action": action, "replacement_item_id": TARGET if action == "replace" else ""},
                    reason="Legacy resolution",
                )
            ]
        )

    case = _replacement_case(payload, before)
    if changed:
        CurationEntry.objects.filter(list_name=list_name, key=SOURCE).update(reason="Edited after export")
    _replace(
        case,
        {
            "target": TARGET,
            "provenance": {
                "decisionId": f"{list_name}:{SOURCE}:fixture",
                "source": list_name,
                "rationale": "Legacy resolution",
            },
        },
    )

    moved = action == "replace" and not changed and not unlinked
    expected_target = [(b, 1), (a, 2), (c, 3)] if moved else [(b, 1)]
    assert _materialized_essential_songs(TARGET) == expected_target
    if moved:
        assert _materialized_essential_songs(SOURCE) == []
    entries = CurationEntry.objects.filter(list_name="essential_songs")
    assert {entry.key: int(entry.values["position"]) for entry in entries} == {
        **{f"{TARGET}\t{mbid}": position for mbid, position in expected_target},
        **({} if moved or unlinked else {f"{SOURCE}\t{a}": 1, f"{SOURCE}\t{c}": 2}),
    }
    if unlinked:
        assert _materialized_essential_songs(SOURCE) == [(a, 1), (c, 2)]


def test_admin_essential_songs_on_an_imported_wikidata_genre_write_their_rules(payload):
    import_graph(_with_overview_pair(payload, SOURCE, True, TARGET, True))
    mbids = ("00000000-0000-4000-8000-00000000000c", "00000000-0000-4000-8000-00000000000a")

    _set_essential_songs_as_admin(TARGET, mbids)

    entries = CurationEntry.objects.filter(list_name="essential_songs", key__startswith=f"{TARGET}\t")
    assert {entry.key: int(entry.values["position"]) for entry in entries} == {
        f"{TARGET}\t{mbids[0]}": 1,
        f"{TARGET}\t{mbids[1]}": 2,
    }


def test_transferred_essential_songs_stay_editable_and_deletable_through_the_curation_api(payload):
    # The transferred entries are keyed by the target's QID, which the graph binds without a Wikidata id: the
    # curation API must still apply their edits and deletions to the target genre.
    mbids = ("00000000-0000-4000-8000-00000000000a", "00000000-0000-4000-8000-00000000000c")

    def before():
        factory = ModelFixtureFactory(None)
        for mbid in mbids:
            factory.create_song(f"Song {mbid}", None, musicbrainz_recording_id=mbid)
        for position, mbid in enumerate(mbids, start=1):
            CurationEntry.objects.create(
                list_name="essential_songs",
                key=f"{SOURCE}\t{mbid}",
                values={"position": position},
                reason="test",
            )

    _replace(_replacement_case(payload, before))
    # The real curation key, not a forced user: a forced PipelineUser cannot be recorded as a history actor.
    curator = APIClient()
    curator.credentials(HTTP_X_API_KEY=settings.CURATION_API_KEY)

    def url(mbid):
        entry = CurationEntry.objects.get(list_name="essential_songs", key=f"{TARGET}\t{mbid}")
        return reverse("curation-entry", kwargs={"list_name": "essential_songs", "uuid": str(entry.uuid)})

    response = curator.patch(url(mbids[0]), data={"row": {"position": "3"}}, format="json")
    assert response.status_code == 200, response.content
    assert _materialized_essential_songs(TARGET) == [(mbids[1], 1), (mbids[0], 2)]

    assert curator.delete(url(mbids[1])).status_code == 204
    assert _materialized_essential_songs(TARGET) == [(mbids[0], 1)]


def _transfer_state():
    curation = sorted(
        (entry.list_name, entry.key, json.dumps(entry.values, sort_keys=True))
        for entry in CurationEntry.objects.filter()
    )
    edges = sorted(
        GenreEdgeRule.objects.filter().values_list("relation", "item_id", "target_item_id", "action", "reason")
    )
    return curation, edges


def test_overview_replacement_hands_the_source_tmt_id_to_the_target(payload):
    case = _replacement_case(payload, _referenced_by_source())
    ids = _tmt_ids()

    _replace(case)

    assert _tmt_ids()[TARGET] == ids[SOURCE]
    assert Genre.objects.get(genre_graph_id=SOURCE).tmt_id is None
    assert GenreTmtIdRedirect.objects.get(tmt_id=ids[TARGET]).genre.genre_graph_id == TARGET


def test_overview_replacement_replay_answers_its_receipt_without_a_second_transfer(payload):
    case = _replacement_case(payload, _referenced_by_source())
    first = _replace(case)
    after_first = _transfer_state()

    replay = _replace(case)

    assert (replay.revision, replay.membership_revision) == (first.revision, first.membership_revision)
    assert GenreGraphImport.objects.count() == 2
    assert _transfer_state() == after_first


def test_overview_replacement_does_not_resurrect_the_source_on_the_next_cycle(payload):
    case = _replacement_case(payload, _referenced_by_source())
    first = _replace(case)
    after_first = _transfer_state()
    exported_on = graph_client("pipeline").get(reverse("curation-export")).json()["exported_on"]

    second = import_reference_graph(
        payload=dict(case.changed, curationExportedOn=exported_on),
        mapping=dict(GenreGraphImport.objects.get(pk=first.revision).mapping),
        expected_revision=first.revision,
        curation_exported_on=exported_on,
        retirements={},
    )

    assert second.revision != first.revision
    assert SOURCE not in GenreGraphImport.objects.get(pk=second.revision).mapping
    assert not Genre.objects.get(genre_graph_id=SOURCE).graph_node.is_active
    assert _transfer_state() == after_first


def test_overview_replacement_replay_with_another_decision_conflicts(payload):
    case = _replacement_case(payload, _referenced_by_source())
    _replace(case)
    after_first = _transfer_state()

    with pytest.raises(GraphRevisionConflict):
        _replace(case, decision=_retirement(None))

    assert GenreGraphImport.objects.count() == 2
    assert _transfer_state() == after_first


def _theme_rule(key):
    return CurationEntry(list_name="theme_genres", key=key, values={}, reason="test")


def test_import_reads_the_curation_state_only_after_a_writer_commits_its_lock(payload):
    """A writer holding the curation lock before the import commits an incident rule; the import, unblocked,
    compares against the committed state and refuses."""
    case = _replacement_case(payload)
    holding, release = Event(), Event()

    def write_incident_rule():
        def write():
            lock_writes(CurationEntry.objects.filter())
            holding.set()
            assert release.wait(10)
            _theme_rule(SOURCE).save()

        in_connection(write)

    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(write_incident_rule)
        assert holding.wait(10)
        importer = pool.submit(in_connection, lambda: _replace(case))
        with pytest.raises(TimeoutError):
            importer.result(timeout=0.1)
        release.set()
        writer.result(timeout=10)
        with pytest.raises(GraphValidationError, match=rf"{SOURCE} -> {TARGET} refused: theme_genres"):
            importer.result(timeout=10)
    assert reference_dataset().revision == case.original.revision


def test_writer_waits_for_an_import_that_already_holds_the_curation_lock(payload, monkeypatch):
    """The import reads its state while it holds the lock: the incident rule lands only after its commit."""
    case = _replacement_case(payload)
    reading, resume = Event(), Event()
    read_state = service._curation_state

    def paused_state():
        reading.set()
        assert resume.wait(10)
        return read_state()

    monkeypatch.setattr(service, "_curation_state", paused_state)

    def write_incident_rule():
        def write():
            lock_writes(CurationEntry.objects.filter())
            _theme_rule(SOURCE).save()

        in_connection(write)

    with ThreadPoolExecutor(max_workers=2) as pool:
        importer = pool.submit(in_connection, lambda: _replace(case))
        assert reading.wait(10)
        writer = pool.submit(write_incident_rule)
        with pytest.raises(TimeoutError):
            writer.result(timeout=0.1)
        resume.set()
        updated = importer.result(timeout=10)
        writer.result(timeout=10)

    assert GenreGraphImport.objects.get(pk=updated.revision).retirements == {
        SOURCE: _overview_replacement(SOURCE, TARGET)
    }
    assert CurationEntry.objects.filter(list_name="theme_genres", key=SOURCE).exists()


def test_restore_older_graph_requires_decision_for_added_concept(payload):
    original = import_graph(payload)
    changed = deepcopy(payload)
    changed["nodes"].append({"id": "LOCAL:added", "name": "Dub", "isOverview": False})
    changed["globalRoots"].append(_global_root("LOCAL:added"))
    _with_own_export(changed)
    mapping = {**GenreGraphImport.objects.get(pk=original.revision).mapping, "LOCAL:added": None}
    updated = import_graph(changed, mapping, original.revision)
    added = Genre.objects.get(genre_graph_id="LOCAL:added")
    with pytest.raises(GraphValidationError, match="Retirements"):
        restore_reference_graph(revision=original.revision, expected_revision=updated.revision)
    restored = restore_reference_graph(
        revision=original.revision,
        expected_revision=updated.revision,
        retirements={"LOCAL:added": _retirement(None)},
    )
    added.refresh_from_db()
    assert added.graph_node_id is not None
    assert not added.graph_node.is_active
    assert current_payload(restored) == current_payload(original)
    reactivated = restore_reference_graph(revision=updated.revision, expected_revision=restored.revision)
    assert current_payload(reactivated) == current_payload(updated)
    assert Genre.objects.get(genre_graph_id="LOCAL:added").pk == added.pk


def test_retirement_failure_rolls_back_attributions_history_and_bindings(payload, monkeypatch):
    original = import_graph(payload)
    song = ModelFixtureFactory(None).create_song("Keep during failed retirement", None)
    provenance = _retirement(None)["provenance"]
    current = write_song_attributions(
        song_id=song.pk,
        attributions={"LOCAL:french-dub": [provenance]},
        expected_revision=original.revision,
        expected_membership_revision=reference_dataset().membership_revision,
        expected_assignment_revision=assignment_revision(song.pk),
    )
    changed = _without_identity(payload, "LOCAL:french-dub")
    mapping = dict(GenreGraphImport.objects.get(pk=original.revision).mapping)
    del mapping["LOCAL:french-dub"]
    history_count = GenreGraphAttributionRevision.objects.count()

    replace = service.replace_validated_graph

    def fail_replacement(**kwargs):
        replace(**kwargs)
        raise RuntimeError("Injected failure after attribution retirement")

    monkeypatch.setattr(service, "replace_validated_graph", fail_replacement)
    with pytest.raises(RuntimeError, match="Injected failure"):
        import_reference_graph(
            payload=changed,
            mapping=mapping,
            expected_revision=current.revision,
            curation_exported_on=changed["curationExportedOn"],
            retirements={"LOCAL:french-dub": _retirement("LOCAL:reggae")},
        )
    assert reference_dataset().revision == current.revision
    assert reference_dataset().membership_revision == current.membership_revision
    assert GenreGraphAttributionRevision.objects.count() == history_count
    assert assignment_snapshot(dataset=reference_dataset(), track_id=song.pk) == {"LOCAL:french-dub": [provenance]}
    assert Genre.objects.get(genre_graph_id="LOCAL:french-dub").graph_node_id is not None


def test_reference_graph_identity_binding_at_global_tree_scale(payload):
    large = deepcopy(payload)
    large["nodes"].extend(
        {"id": f"LOCAL:scale-{index}", "name": f"Scale {index}", "isOverview": False}
        for index in range(1710 - len(large["nodes"]))
    )
    large["globalRoots"].extend(_global_root(f"LOCAL:scale-{index}") for index in range(1710 - len(payload["nodes"])))
    original = import_graph(large)
    assert Genre.objects.filter(graph_node__dataset_id="grow").count() == 1710
    mapping = dict(GenreGraphImport.objects.get(pk=original.revision).mapping)
    changed = _without_identity(large, "LOCAL:scale-0")
    retired_uuid = mapping.pop("LOCAL:scale-0")
    updated = import_reference_graph(
        payload=changed,
        mapping=mapping,
        expected_revision=original.revision,
        curation_exported_on=changed["curationExportedOn"],
        retirements={"LOCAL:scale-0": _retirement(None)},
    )
    restored = restore_reference_graph(revision=original.revision, expected_revision=updated.revision)
    assert len(current_payload(restored)["nodes"]) == 1710
    assert str(Genre.objects.get(genre_graph_id="LOCAL:scale-0").pk) == retired_uuid


def test_retirement_api_hides_archived_genres(payload):
    original = import_graph(payload)
    retired = Genre.objects.get(genre_graph_id="LOCAL:french-dub")
    changed = _without_identity(payload, "LOCAL:french-dub")
    mapping = dict(GenreGraphImport.objects.get(pk=original.revision).mapping)
    del mapping["LOCAL:french-dub"]
    response = graph_client("pipeline").put(
        reverse("reference-graph"),
        {
            "graph": changed,
            "mapping": mapping,
            "expectedRevision": str(original.revision),
            "retirements": {"LOCAL:french-dub": _retirement(None)},
        },
        format="json",
    )
    assert response.status_code == 200, response.data
    client = APIClient()
    assert client.get(reverse("genre-detail", kwargs={"pk": retired.pk})).status_code == 404
    songs = client.get(reverse("song-list"), {"genre": str(retired.pk)})
    assert songs.status_code == 200, songs.content
    assert songs.json()["results"] == []
    loaded = client.get(reverse("reference-graph")).json()
    assert "LOCAL:french-dub" not in loaded["mapping"]
    assert Genre.objects.filter(pk=retired.pk).exists()


@pytest.mark.parametrize(
    "mutation", ["clear", "rebind", "rename", "delete_criteria", "delete_genre", "move_genre", "mismatch"]
)
def test_database_preserves_permanent_graph_bindings(payload, mutation):
    import_graph(payload)
    genre = Genre.objects.get(genre_graph_id="LOCAL:dub")
    other = Genre.objects.get(genre_graph_id="LOCAL:french-dub")
    quote = connection.ops.quote_name
    criteria_table = quote(Genre._meta.get_field("graph_node").model._meta.db_table)
    genre_table = quote(Genre._meta.db_table)
    prepared_pk = Genre._meta.get_field("uuid").get_db_prep_value(genre.pk, connection)

    def corrupt():
        with connection.cursor() as cursor:
            mutate(cursor)

    def mutate(cursor):
        if mutation == "clear":
            cursor.execute(
                f"UPDATE {criteria_table} SET graph_node_id = NULL, semantic_identity = NULL WHERE uuid = %s",
                [prepared_pk],
            )
        elif mutation == "rebind":
            cursor.execute(
                f"UPDATE {criteria_table} SET graph_node_id = %s WHERE uuid = %s", [other.graph_node_id, prepared_pk]
            )
        elif mutation == "rename":
            cursor.execute(
                f"UPDATE {criteria_table} SET semantic_identity = 'LOCAL:stolen' WHERE uuid = %s", [prepared_pk]
            )
        elif mutation == "mismatch":
            unbound = ModelFixtureFactory(None).create_genre("Unbound")
            cursor.execute(
                f"UPDATE {criteria_table} SET semantic_identity = 'LOCAL:missing' WHERE uuid = %s",
                [Genre._meta.get_field("uuid").get_db_prep_value(unbound.pk, connection)],
            )
        elif mutation == "delete_criteria":
            cursor.execute(f"DELETE FROM {criteria_table} WHERE uuid = %s", [prepared_pk])
        elif mutation == "move_genre":
            cursor.execute(
                f"UPDATE {genre_table} SET criteria_ptr_id = %s WHERE criteria_ptr_id = %s",
                [Genre._meta.get_field("uuid").get_db_prep_value(other.pk, connection), prepared_pk],
            )
        else:
            cursor.execute(f"DELETE FROM {genre_table} WHERE criteria_ptr_id = %s", [prepared_pk])

    message = "Graph binding must match" if mutation == "mismatch" else "Permanent graph"
    with pytest.raises(IntegrityError, match=message), transaction.atomic():
        corrupt()
    genre.refresh_from_db()
    assert genre.genre_graph_id == "LOCAL:dub"
    assert genre.graph_node.identity == "LOCAL:dub"


@pytest.mark.parametrize("dataset_key,identity", [("other", "LOCAL:free"), ("grow", "LOCAL:different")])
def test_unbound_genre_cannot_claim_incompatible_free_node(dataset_key, identity):
    dataset = GenreGraphDataset.objects.create(
        key=dataset_key, contract_version=8, curation_exported_on=datetime(2026, 1, 1, tzinfo=UTC)
    )
    node = GenreGraphNode.objects.create(dataset=dataset, identity=identity, is_umbrella=False, is_overview=False)
    genre = ModelFixtureFactory(None).create_genre("Unbound")
    with pytest.raises(IntegrityError, match="Graph binding must match"), transaction.atomic():
        Genre.objects.filter(pk=genre.pk).update(graph_node=node, genre_graph_id="LOCAL:free")
    genre.refresh_from_db()
    assert genre.graph_node_id is None
    assert genre.genre_graph_id is None


def test_graph_retirement_invalidates_genre_tree_token(payload):
    dataset = import_graph(payload)
    before = GenreTreeVersion.current_token()
    retired = dataset.nodes.get(identity="LOCAL:french-dub")
    with connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE {connection.ops.quote_name(retired._meta.db_table)} SET is_active = FALSE WHERE id = %s",
            [retired.pk],
        )
    assert GenreTreeVersion.current_token() != before


def test_graph_import_rejects_roots_differing_from_the_export(payload):
    record_export(payload["curationExportedOn"], ["Q1"])
    with pytest.raises(GraphValidationError, match="globalRoots differ"):
        import_reference_graph(
            payload=payload,
            mapping={node["id"]: None for node in payload["nodes"]},
            expected_revision=None,
            curation_exported_on=payload["curationExportedOn"],
        )


def test_graph_import_rejects_an_export_without_snapshot(payload):
    record_graph_export(payload)
    CurationExport.objects.update(snapshot=None)
    with pytest.raises(GraphValidationError, match="predates snapshots"):
        import_reference_graph(
            payload=payload,
            mapping={node["id"]: None for node in payload["nodes"]},
            expected_revision=None,
            curation_exported_on=payload["curationExportedOn"],
        )


def test_restore_does_not_need_the_original_export_to_be_kept(payload):
    original = import_graph(payload)
    changed = deepcopy(payload)
    changed["nodes"][0]["name"] = "Renamed"
    mapping = GenreGraphImport.objects.get(pk=original.revision).mapping
    updated = import_graph(changed, mapping, original.revision)
    CurationExport.objects.all().delete()
    restored = restore_reference_graph(revision=original.revision, expected_revision=updated.revision)
    assert current_payload(restored) == current_payload(original)


@pytest.mark.parametrize("previous", [None, "off", "on"])
def test_managed_graph_cutover_uses_final_projection_and_restores_setting(payload, previous):
    canonical = ModelFixtureFactory(None).create_song("Assigned", None)
    unassigned = ModelFixtureFactory(None).create_song("Unassigned", None)
    genre = ModelFixtureFactory(None).create_genre("Existing")
    mapping = {node["id"]: None for node in payload["nodes"]}
    mapping["LOCAL:french-dub"] = str(genre.pk)
    record_graph_export(payload)

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('grow.membership_maintenance', true)")
        if previous is not None:
            cursor.execute("SELECT set_config('grow.membership_maintenance', %s, true)", [previous])
        else:
            assert cursor.fetchone()[0] in (None, "")
        cursor.execute(
            "CREATE TEMP TABLE song_genre_trace (track_id uuid, old_genre uuid, new_genre uuid) ON COMMIT DROP"
        )
        cursor.execute(
            """CREATE FUNCTION pg_temp.trace_song_genre() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO song_genre_trace VALUES (NEW.track_id, OLD.genre_id, NEW.genre_id);
                RETURN NEW;
            END $$"""
        )
        cursor.execute(
            """CREATE TRIGGER trace_song_genre AFTER UPDATE OF genre_id ON grow_song
            FOR EACH ROW WHEN (OLD.genre_id IS DISTINCT FROM NEW.genre_id)
            EXECUTE FUNCTION pg_temp.trace_song_genre()"""
        )
        with reject_scalar_genre_projection():
            imported = import_graph(payload, mapping)
        genre.refresh_from_db()  # the import bound the genre to its graph node
        # A curation write projects the scalar genre, which the rejection above forbids and maintenance mode defers:
        # it runs with maintenance off, then the setting under test is restored.
        cursor.execute("SELECT set_config('grow.membership_maintenance', 'off', true)")
        set_song_genre(
            canonical, genre, provenance={"decisionId": "test-cutover", "source": "test", "rationale": "Synthetic."}
        )
        cursor.execute("SELECT set_config('grow.membership_maintenance', %s, true)", [previous or ""])
        cursor.execute("TRUNCATE song_genre_trace")
        current = GenreGraphDataset.objects.get(pk=DATASET_KEY)
        with reject_scalar_genre_projection():
            replay = import_graph(payload, mapping, current.revision)
            cursor.execute("SELECT * FROM song_genre_trace")
            assert cursor.fetchall() == []
            changed = _without_identity(payload, "LOCAL:french-dub")
            receipt = GenreGraphImport.objects.get(pk=imported.revision)
            del receipt.mapping["LOCAL:french-dub"]
            import_reference_graph(
                payload=changed,
                mapping=receipt.mapping,
                expected_revision=current.revision,
                curation_exported_on=changed["curationExportedOn"],
                retirements={"LOCAL:french-dub": _retirement("LOCAL:reggae")},
            )
            target = Genre.objects.get(genre_graph_id="LOCAL:reggae")
            cursor.execute("SELECT * FROM song_genre_trace")
            assert cursor.fetchall() == [(canonical.pk, genre.pk, target.pk)]
        assert (replay.revision, replay.membership_revision) == (current.revision, current.membership_revision)
        assert (
            dict(Song.objects.values_list("pk", "membership_genre_id"))
            == derived_song_genres()
            == {
                canonical.pk: target.pk,
                unassigned.pk: None,
            }
        )
        cursor.execute("SELECT current_setting('grow.membership_maintenance', true)")
        assert cursor.fetchone()[0] == (previous or "")
        cursor.execute("DROP TRIGGER trace_song_genre ON grow_song")
        cursor.execute("DROP FUNCTION pg_temp.trace_song_genre()")


def test_error_after_final_projection_rolls_back_and_restores_setting(payload, monkeypatch):
    original = import_graph(payload)
    genre = Genre.objects.get(genre_graph_id="LOCAL:french-dub")
    song = ModelFixtureFactory(None).create_song("Affected", genre)
    write_song_attributions(
        song_id=song.pk,
        attributions={"LOCAL:french-dub": [_retirement(None)["provenance"]]},
        expected_revision=original.revision,
        expected_membership_revision=original.membership_revision,
        expected_assignment_revision=assignment_revision(song.pk),
    )
    mapping = GenreGraphImport.objects.get(pk=original.revision).mapping
    del mapping["LOCAL:french-dub"]
    changed = _without_identity(payload, "LOCAL:french-dub")
    finish = service.SongMaterialization.finish

    def fail_after_update(materialization):
        assert finish(materialization) == 1
        assert Song.objects.get(pk=song.pk).membership_genre_id is None
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 / 0")

    monkeypatch.setattr(service.SongMaterialization, "finish", fail_after_update)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT set_config('grow.membership_maintenance', 'off', true)")
        with pytest.raises(DatabaseError, match="division by zero"):
            import_reference_graph(
                payload=changed,
                mapping=mapping,
                expected_revision=original.revision,
                curation_exported_on=changed["curationExportedOn"],
                retirements={"LOCAL:french-dub": _retirement(None)},
            )
        cursor.execute("SELECT current_setting('grow.membership_maintenance', true)")
        assert cursor.fetchone()[0] == "off"
        assert reference_dataset().revision == original.revision
        assert Song.objects.get(pk=song.pk).membership_genre_id == genre.pk
        assert verify_catalogue_counts()["catalogue"].valid


def test_graph_parents_lists_non_overview_classification_parents(payload):
    assert GenreManager._graph_parents("LOCAL:roots") == frozenset()
    import_graph(payload)
    assert GenreManager._graph_parents("LOCAL:roots") == frozenset({"LOCAL:reggae"})
    assert GenreManager._graph_parents("LOCAL:unknown") == frozenset()


def _renamed(payload, renames):
    """The graph with identities replaced, as an export where a Wikidata item replaces a LOCAL one."""
    changed = deepcopy(payload)
    for node in changed["nodes"]:
        node["id"] = renames.get(node["id"], node["id"])
    for row in changed["relations"]:
        row["childId"] = renames.get(row["childId"], row["childId"])
        row["parentId"] = renames.get(row["parentId"], row["parentId"])
    for row in changed["globalRoots"]:
        row["nodeId"] = renames.get(row["nodeId"], row["nodeId"])
    return _with_own_export(changed)


def _tmt_ids():
    return dict(Genre.objects.filter(genre_graph_id__isnull=False).values_list("genre_graph_id", "tmt_id"))


def _mapping_of(revision):
    return dict(GenreGraphImport.objects.get(pk=revision).mapping)


def test_tmt_ids_are_minted_from_identity_and_survive_a_reimport(payload):
    first = import_graph(payload)
    ids = _tmt_ids()
    assert ids and all(tmt_id == mint_tmt_id(identity) for identity, tmt_id in ids.items())

    changed = _with_own_export(deepcopy(payload))
    import_reference_graph(
        payload=changed,
        mapping=_mapping_of(first.revision),
        expected_revision=first.revision,
        curation_exported_on=changed["curationExportedOn"],
    )
    assert _tmt_ids() == ids


def test_renamed_identity_hands_its_id_to_the_new_item(payload):
    original = import_graph(payload)
    before = _tmt_ids()
    renamed = _renamed(payload, {"LOCAL:french-dub": "Q98528253"})
    mapping = _mapping_of(original.revision)
    del mapping["LOCAL:french-dub"]
    mapping["Q98528253"] = None

    import_reference_graph(
        payload=renamed,
        mapping=mapping,
        expected_revision=original.revision,
        curation_exported_on=renamed["curationExportedOn"],
        retirements={"LOCAL:french-dub": _retirement("Q98528253")},
    )

    assert _tmt_ids() == {**before, "LOCAL:french-dub": None, "Q98528253": before["LOCAL:french-dub"]}
    assert not GenreTmtIdRedirect.objects.exists()


def test_renamed_wikidata_identity_hands_its_id_to_an_adopted_legacy_row(payload):
    first = import_graph(_renamed(payload, {"LOCAL:french-dub": "Q111"}))
    before = _tmt_ids()
    ModelFixtureFactory(None).create_genre("Legacy", wikidata_id="Q222")
    renamed = _renamed(_renamed(payload, {"LOCAL:french-dub": "Q111"}), {"Q111": "Q222"})
    mapping = _mapping_of(first.revision)
    del mapping["Q111"]
    mapping["Q222"] = None

    import_reference_graph(
        payload=renamed,
        mapping=mapping,
        expected_revision=first.revision,
        curation_exported_on=renamed["curationExportedOn"],
        retirements={"Q111": _retirement("Q222")},
    )

    assert _tmt_ids() == {**before, "Q111": None, "Q222": before["Q111"]}
    assert not GenreTmtIdRedirect.objects.exists()


def test_absorbed_identity_redirects_to_the_target_that_keeps_its_id(payload):
    renamed = _renamed(payload, {"LOCAL:french-dub": "Q111", "LOCAL:dub": "Q222"})
    first = import_graph(renamed)
    ids = _tmt_ids()
    changed = _without_identity(renamed, "Q111")
    mapping = _mapping_of(first.revision)
    del mapping["Q111"]

    import_reference_graph(
        payload=changed,
        mapping=mapping,
        expected_revision=first.revision,
        curation_exported_on=changed["curationExportedOn"],
        retirements={"Q111": _retirement("Q222")},
    )

    assert Genre.objects.get(genre_graph_id="Q111").tmt_id is None
    assert _tmt_ids()["Q222"] == ids["Q222"]
    target = Genre.objects.get(genre_graph_id="Q222")
    assert GenreTmtIdRedirect.objects.get(tmt_id=ids["Q111"]).genre_id == target.pk
    response = APIClient().get(reverse("genre-by-tmt-id", kwargs={"tmt_id": ids["Q111"]}))
    assert response.status_code == 200
    assert response.json()["uuid"] == str(target.pk)
    assert response.json()["tmtId"] == ids["Q222"]
    missing = APIClient().get(reverse("genre-by-tmt-id", kwargs={"tmt_id": "tmtg_0000000000"}))
    assert missing.status_code == 404


def test_reactivated_identity_mints_the_first_free_attempt(payload):
    original = import_graph(payload)
    renamed = _renamed(payload, {"LOCAL:french-dub": "Q98528253"})
    mapping = _mapping_of(original.revision)
    del mapping["LOCAL:french-dub"]
    mapping["Q98528253"] = None
    carried = import_reference_graph(
        payload=renamed,
        mapping=mapping,
        expected_revision=original.revision,
        curation_exported_on=renamed["curationExportedOn"],
        retirements={"LOCAL:french-dub": _retirement("Q98528253")},
    )

    # The item leaves the graph without a target, so it keeps the id; the LOCAL identity then returns.
    back = _with_own_export(_with_own_export(deepcopy(payload)))
    import_reference_graph(
        payload=back,
        mapping=_mapping_of(original.revision),
        expected_revision=carried.revision,
        curation_exported_on=back["curationExportedOn"],
        retirements={"Q98528253": _retirement(None)},
    )

    assert Genre.objects.get(genre_graph_id="Q98528253").tmt_id == mint_tmt_id("LOCAL:french-dub")
    assert Genre.objects.get(genre_graph_id="LOCAL:french-dub").tmt_id == mint_tmt_id("LOCAL:french-dub", 1)


def test_local_replaced_by_an_existing_wikidata_item_hands_over_its_id(payload):
    first = import_graph(_renamed(payload, {"LOCAL:dub": "Q222"}))
    ids = _tmt_ids()
    changed = _without_identity(_renamed(payload, {"LOCAL:dub": "Q222"}), "LOCAL:french-dub")
    mapping = _mapping_of(first.revision)
    del mapping["LOCAL:french-dub"]

    import_reference_graph(
        payload=changed,
        mapping=mapping,
        expected_revision=first.revision,
        curation_exported_on=changed["curationExportedOn"],
        retirements={"LOCAL:french-dub": _retirement("Q222")},
    )

    assert _tmt_ids()["Q222"] == ids["LOCAL:french-dub"]
    assert Genre.objects.get(genre_graph_id="LOCAL:french-dub").tmt_id is None
    assert GenreTmtIdRedirect.objects.get(tmt_id=ids["Q222"]).genre.genre_graph_id == "Q222"


def _merge_rule(source, target, operation, provenance):
    return CurationEntry.objects.create(
        list_name="genre_merges",
        key=f"{source}\t{target}",
        values={
            "operation": operation,
            "decision_id": provenance["decisionId"],
            "decision_source": provenance["source"],
        },
        reason=provenance["rationale"],
    )


def _curated_retirement(payload, source, operation):
    """An import that retires `source` into `Q222` under its stored `genre_merges` rule."""
    renamed = _renamed(payload, {"LOCAL:dub": "Q222", **({"LOCAL:french-dub": source} if source == "Q111" else {})})
    first = import_graph(renamed)
    decision = {**_retirement("Q222"), "operation": operation}
    _merge_rule(source, "Q222", operation, decision["provenance"])
    changed = _without_identity(renamed, source)
    mapping = _mapping_of(first.revision)
    del mapping[source]
    return SimpleNamespace(
        original=first, changed=changed, mapping=mapping, retirements={source: decision}, ids=_tmt_ids()
    )


def _redirects():
    return {row.tmt_id: row.genre.genre_graph_id for row in GenreTmtIdRedirect.objects.select_related("genre")}


@pytest.mark.parametrize("operation", ["merge", "replace"])
@pytest.mark.parametrize("source", ["LOCAL:french-dub", "Q111"])
def test_curated_retirement_operation_decides_the_surviving_tmt_id(payload, source, operation):
    state = _curated_retirement(payload, source, operation)

    updated = _replay(state)

    kept, redirected = state.ids["Q222"], state.ids[source]
    if operation == "replace":
        kept, redirected = redirected, kept
    assert _tmt_ids()["Q222"] == kept
    assert Genre.objects.get(genre_graph_id=source).tmt_id is None
    assert _redirects() == {redirected: "Q222"}
    target = Genre.objects.get(genre_graph_id="Q222")
    for tmt_id in (kept, redirected):
        response = APIClient().get(reverse("genre-by-tmt-id", kwargs={"tmt_id": tmt_id}))
        assert response.status_code == 200
        assert response.json()["uuid"] == str(target.pk)

    ids, redirects = _tmt_ids(), _redirects()
    assert _replay(state).revision == updated.revision
    assert (_tmt_ids(), _redirects()) == (ids, redirects)

    later = _with_own_export(deepcopy(state.changed))
    import_reference_graph(
        payload=later,
        mapping=_mapping_of(updated.revision),
        expected_revision=updated.revision,
        curation_exported_on=later["curationExportedOn"],
    )
    assert (_tmt_ids(), _redirects()) == (ids, redirects)


@pytest.mark.parametrize("operation", ["merge", "replace"])
def test_curated_retirement_of_a_source_with_two_targets_is_refused(payload, operation):
    state = _curated_retirement(payload, "LOCAL:french-dub", operation)
    _merge_rule(
        "LOCAL:french-dub",
        "LOCAL:reggae",
        operation,
        {"decisionId": "second", "source": "fixture", "rationale": "Conflicting rule"},
    )
    revision = service.reference_dataset().revision

    with pytest.raises(GraphValidationError, match="Curated retirement must match its genre_merges rule"):
        _replay(state)

    assert service.reference_dataset().revision == revision
    assert _tmt_ids() == state.ids
    assert not GenreTmtIdRedirect.objects.exists()


def test_two_local_sources_into_one_target_leave_redirects_and_keep_the_target_id(payload):
    renamed = _renamed(payload, {"LOCAL:dub": "Q222"})
    first = import_graph(renamed)
    ids = _tmt_ids()
    changed = _without_identity(_without_identity(renamed, "LOCAL:french-dub"), "LOCAL:jamaican-dub")
    mapping = _mapping_of(first.revision)
    del mapping["LOCAL:french-dub"]
    del mapping["LOCAL:jamaican-dub"]

    import_reference_graph(
        payload=changed,
        mapping=mapping,
        expected_revision=first.revision,
        curation_exported_on=changed["curationExportedOn"],
        retirements={
            "LOCAL:french-dub": _retirement("Q222"),
            "LOCAL:jamaican-dub": _retirement("Q222"),
        },
    )

    redirects = {row.tmt_id: row.genre.genre_graph_id for row in GenreTmtIdRedirect.objects.select_related("genre")}
    assert redirects == {ids["LOCAL:french-dub"]: "Q222", ids["LOCAL:jamaican-dub"]: "Q222"}
    assert _tmt_ids()["Q222"] == ids["Q222"]


def _retired_french_dub(payload):
    """The import that retires `LOCAL:french-dub`: its revision is what a retry of the same import must answer."""
    original = import_graph(payload)
    changed = _without_identity(payload, "LOCAL:french-dub")
    mapping = dict(GenreGraphImport.objects.get(pk=original.revision).mapping)
    del mapping["LOCAL:french-dub"]
    retirements = {"LOCAL:french-dub": _retirement(None)}
    updated = import_reference_graph(
        payload=changed,
        mapping=mapping,
        expected_revision=original.revision,
        curation_exported_on=changed["curationExportedOn"],
        retirements=retirements,
    )
    return SimpleNamespace(
        original=original, updated=updated, changed=changed, mapping=mapping, retirements=retirements
    )


def _replay(state, **overrides):
    options = {
        "payload": state.changed,
        "mapping": state.mapping,
        "expected_revision": state.original.revision,
        "curation_exported_on": state.changed["curationExportedOn"],
        "retirements": state.retirements,
    }
    return import_reference_graph(**(options | overrides))


def test_replay_at_stale_revision_answers_the_import_that_produced_current(payload):
    state = _retired_french_dub(payload)
    stats = service.GraphPublicationStats()

    replay = _replay(state, publication_stats=stats)

    assert (replay.revision, replay.membership_revision) == (state.updated.revision, state.updated.membership_revision)
    assert stats.unchanged
    assert GenreGraphImport.objects.count() == 2


@pytest.mark.parametrize("retirements", [None, {"LOCAL:french-dub": _retirement("LOCAL:reggae")}])
def test_stale_replay_with_other_retirements_conflicts(payload, retirements):
    state = _retired_french_dub(payload)

    with pytest.raises(GraphRevisionConflict):
        _replay(state, retirements=retirements)
    assert GenreGraphImport.objects.count() == 2


def test_stale_replay_that_rebinds_an_identity_is_rejected(payload):
    state = _retired_french_dub(payload)
    mapping = {**state.mapping, "LOCAL:dub": state.mapping["LOCAL:reggae"]}

    with pytest.raises(GraphValidationError, match="rebind"):
        _replay(state, mapping=mapping)


def test_stale_import_of_a_changed_graph_conflicts(payload):
    state = _retired_french_dub(payload)

    with pytest.raises(GraphRevisionConflict):
        import_reference_graph(
            payload=payload,
            mapping=dict(GenreGraphImport.objects.get(pk=state.original.revision).mapping),
            expected_revision=state.original.revision,
            curation_exported_on=payload["curationExportedOn"],
        )


def test_stale_replay_without_a_receipt_conflicts(payload):
    state = _retired_french_dub(payload)
    GenreGraphDataset.objects.filter(pk=service.DATASET_KEY).update(revision=uuid4())

    with pytest.raises(GraphRevisionConflict):
        _replay(state)


def _with_world(payload):
    """The fixture's `LOCAL:world` grouping under the World item id the root contract names."""
    renamed = json.loads(json.dumps(payload).replace('"LOCAL:world"', f'"{WORLD_ROOT_ID}"'))
    record_graph_export(renamed)
    return renamed


def _read_roots():
    url = reverse("reference-graph-roots")
    response = APIClient().get(url)
    return response, assert_response_matches_schema(response, url)


def _genre(identity):
    return Genre.objects.get(genre_graph_id=identity)


def test_roots_list_global_roots_and_world_and_report_the_rest(payload):
    dataset = import_graph(_with_world(payload))
    response, result = _read_roots()
    reggae, world, rome = _genre("LOCAL:reggae"), _genre(WORLD_ROOT_ID), _genre("LOCAL:ancient-rome")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert result["revision"] == str(dataset.revision)
    assert parse_datetime(result["curationExportedOn"]) == parse_datetime(payload["curationExportedOn"])
    assert result["roots"] == [
        {"tmtId": reggae.tmt_id, "name": reggae.name, "role": "global"},
        {"tmtId": world.tmt_id, "name": world.name, "role": "world"},
    ]
    assert result["missingRoots"] == []
    assert result["unexpectedRoots"] == [{"nodeId": "LOCAL:ancient-rome", "tmtId": rome.tmt_id, "name": rome.name}]
    assert _read_roots()[1] == result


def test_roots_agree_once_every_overview_is_placed(payload):
    changed = _with_world(payload)
    changed["relations"].append(
        {
            **changed["relations"][0],
            "childId": "LOCAL:ancient-rome",
            "parentId": WORLD_ROOT_ID,
            "type": "classification",
        }
    )
    import_graph(changed)
    result = _read_roots()[1]
    assert [root["role"] for root in result["roots"]] == ["global", "world"]
    assert result["missingRoots"] == []
    assert result["unexpectedRoots"] == []


def test_roots_report_a_missing_world(payload):
    import_graph(payload)
    result = _read_roots()[1]
    assert [root["role"] for root in result["roots"]] == ["global"]
    assert result["missingRoots"] == [{"nodeId": WORLD_ROOT_ID, "role": "world"}]
    assert [root["nodeId"] for root in result["unexpectedRoots"]] == ["LOCAL:ancient-rome", "LOCAL:world"]


def test_roots_refuse_an_official_root_without_tmt_id(payload):
    import_graph(_with_world(payload))
    Genre.objects.filter(genre_graph_id="LOCAL:reggae").update(tmt_id=None)
    response, result = _read_roots()
    assert response.status_code == 400
    assert "LOCAL:reggae" in result["detail"]


def test_roots_read_a_stored_contract_8_graph(payload):
    original = import_graph(_with_world(payload))
    archived = current_payload(original)
    archived["contractVersion"] = 8
    revision = uuid4()
    GenreGraphRevision.objects.create(dataset=original, revision=revision, payload=archived)
    GenreGraphDataset.objects.filter(pk=original.pk).update(contract_version=8, revision=revision)
    response, result = _read_roots()
    assert response.status_code == 200
    assert result["revision"] == str(revision)


def test_roots_without_a_graph_are_refused():
    response, _ = _read_roots()
    assert response.status_code == 400


def _classified(payload, child, parent):
    provenance = {"decisionId": f"test-{child}", "source": "test", "rationale": "placement"}
    payload["relations"].append(
        {"childId": child, "parentId": parent, "type": "classification", "provenance": provenance}
    )


def _exact_roots(payload):
    exact = _with_world(payload)
    _classified(exact, "LOCAL:ancient-rome", WORLD_ROOT_ID)
    return exact


def _substituted_root(payload):
    """World under an overview that takes its place: as many roots as the exact set."""
    changed = _with_world(payload)
    next(node for node in changed["nodes"] if node["id"] == "LOCAL:ancient-rome")["isUmbrella"] = True
    _classified(changed, WORLD_ROOT_ID, "LOCAL:ancient-rome")
    return changed


def _root_alerts():
    reasons = ("unexpected_root", "missing_root")
    items = CurationReviewItem.objects.filter(reason__in=reasons).order_by("reason", "item_id")
    return list(items.values_list("reason", "item_id"))


@pytest.mark.parametrize(
    "build, expected",
    [
        (_exact_roots, []),
        (_with_world, [("unexpected_root", "LOCAL:ancient-rome")]),
        (
            lambda payload: payload,
            [
                ("missing_root", WORLD_ROOT_ID),
                ("unexpected_root", "LOCAL:ancient-rome"),
                ("unexpected_root", "LOCAL:world"),
            ],
        ),
        (_substituted_root, [("missing_root", WORLD_ROOT_ID), ("unexpected_root", "LOCAL:ancient-rome")]),
    ],
    ids=["exact", "extra-overview", "missing", "same-count-substitution"],
)
def test_root_mismatches_are_reported_on_publication(payload, build, expected):
    import_graph(build(payload))
    assert _root_alerts() == expected


def test_root_alert_evidence_names_the_node_and_its_parents(payload):
    import_graph(_substituted_root(payload))
    missing = CurationReviewItem.objects.get(reason="missing_root")
    assert missing.evidence == {
        "role": "world",
        "parentIds": ["LOCAL:ancient-rome"],
        "name": "Regional groupings",
    }
    unexpected = CurationReviewItem.objects.get(reason="unexpected_root")
    assert unexpected.evidence == {"name": "Music of Ancient Rome", "unplacedDescendants": 0}


def test_missing_root_absent_from_the_graph_has_no_parent_nor_name(payload):
    import_graph(payload)
    missing = CurationReviewItem.objects.get(reason="missing_root")
    assert missing.evidence == {"role": "world", "parentIds": []}


def test_root_alerts_follow_each_publication(payload):
    dataset = import_graph(_with_world(payload))
    original = dataset.revision
    assert _root_alerts() == [("unexpected_root", "LOCAL:ancient-rome")]
    mapping = GenreGraphImport.objects.get(pk=original).mapping
    fixed = _exact_roots(payload)
    dataset = import_graph(fixed, mapping, original)
    assert _root_alerts() == []
    restore_reference_graph(revision=original, expected_revision=dataset.revision)
    assert _root_alerts() == [("unexpected_root", "LOCAL:ancient-rome")]


def test_identity_and_intersection_overviews_keep_their_genres_across_imports(payload):
    identity, intersection = "LOCAL:identity-franco-main", "LOCAL:intersection-france-franco-main"
    relation = next(row for row in payload["relations"] if row["childId"] == "LOCAL:france")
    payload["nodes"] += [
        {"id": identity, "name": "Francophone music", "isOverview": True, "isUmbrella": True},
        {"id": intersection, "name": "Francophone music of France", "isOverview": True, "isUmbrella": False},
    ]
    payload["relations"] += [
        {**relation, "childId": identity},
        {**relation, "childId": intersection, "parentId": "LOCAL:france"},
        {**relation, "childId": intersection, "parentId": identity},
    ]

    def primary_keys():
        return {
            genre.graph_node.identity: genre.pk
            for genre in Genre.objects.select_related("graph_node")
            if genre.graph_node.identity in (identity, intersection)
        }

    def reimport(revision):
        changed = _with_own_export(deepcopy(payload))
        return import_reference_graph(
            payload=changed,
            mapping=_mapping_of(revision),
            expected_revision=revision,
            curation_exported_on=changed["curationExportedOn"],
        )

    first = import_graph(payload)
    created = primary_keys()
    assert set(created) == {identity, intersection}
    empty = reimport(first.revision)
    assert primary_keys() == created

    song = ModelFixtureFactory(None).create_song("intersection", None)
    populated = write_song_attributions(
        song_id=song.pk,
        attributions={intersection: [{"decisionId": "test", "source": "fixture", "rationale": "Explicit assignment"}]},
        expected_revision=empty.revision,
        expected_membership_revision=empty.membership_revision,
        expected_assignment_revision=assignment_revision(song.pk),
    )
    reimport(populated.revision)

    assert primary_keys() == created
    genre_of_song = Song.objects.get(pk=song.pk).membership_genre_id
    assert genre_of_song == created[intersection]
    assert derived_song_genres() == {song.pk: genre_of_song}
