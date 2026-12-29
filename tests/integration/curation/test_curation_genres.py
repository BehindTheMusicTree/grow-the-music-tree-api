import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.genre_graph.storage import current_payload

from grow.authentication.Principal import Principal
from grow.curation.admin_rules import admin_provenance, upsert_admin_rule
from grow.curation.rows import WRITE_LOCK_ID
from grow.genre_graph.models import GenreClassificationParent, GenreGraphImport
from grow.genre_graph.service import import_reference_graph, restore_reference_graph
from grow.genre_music.source_gate import SOURCE_LOCK_KEY
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationExport import CurationExport
from grow.model.curation.CurationSyncState import CurationSyncState
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.history.HistoryEntry import HistoryEntry
from grow.model.user.UserProfile import UserProfile
from tests.integration.criteria.catalogue.test_catalogue_projection_concurrency import in_connection
from tests.utils.curation_export import record_graph_export

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def reference_configuration(db):
    CriteriaType.objects.get_or_create(pk=0, defaults={"label": "genre"})
    GenreTreeVersion.objects.get_or_create(pk=1, defaults={"token": uuid4(), "closure_token": uuid4()})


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


def _client(role="admin"):
    user = User.objects.create_user(username=role)
    UserProfile.objects.create(user=user, pseudo=role)
    client = APIClient()
    client.force_authenticate(user=user, token=Principal(role=role, email=None, sub=f"{role}-sub"))
    return client


@pytest.fixture
def admin():
    return _client()


def declare_reggae():
    """The fixture's global root as curation declares a `LOCAL:` node: an edge can only name a declared one."""
    actor = User.objects.create_user(username="gold")
    UserProfile.objects.create(user=actor, pseudo="gold")
    upsert_admin_rule(
        "genre_additions",
        {"item_id": "LOCAL:reggae", "is_overview": False, "label": "Reggae"},
        actor,
        provenance=admin_provenance(actor, "genre-addition"),
    )
    upsert_admin_rule(
        "global_roots",
        {"item_id": "LOCAL:reggae", "decision_id": "reggae-root", "decision_source": "gold"},
        actor,
    )


@pytest.fixture
def dataset(payload):
    declare_reggae()
    return import_graph(payload)


def _reggae():
    return Genre.objects.get(genre_graph_id="LOCAL:reggae")


def _create(client, name="Dub techno revival", parent=None, **extra):
    data = {"name": name, "parent": str(parent or _reggae().uuid), **extra}
    return client.post(reverse("curation-genres"), data=data, format="json")


def _cancel(client, item_id):
    return client.delete(reverse("curation-genre", args=[item_id]))


def _written():
    return (
        CurationEntry.objects.count(),
        GenreEdgeRule.objects.count(),
        Genre.objects.count(),
        HistoryEntry.objects.count(),
    )


def _actor():
    return User.objects.get(username="admin")


def test_create_writes_one_addition_and_one_edge_only(dataset, admin):
    entries, edges, genres, _ = _written()
    token = GenreTreeVersion.objects.get(pk=1).token

    response = _create(admin)

    assert response.status_code == status.HTTP_201_CREATED, response.json()
    parent = _reggae()
    assert response.json() == {
        "itemId": "LOCAL:dub-techno-revival",
        "name": "Dub techno revival",
        "parent": str(parent.uuid),
    }
    assert _written()[:3] == (entries + 1, edges + 1, genres)
    assert GenreTreeVersion.objects.get(pk=1).token == token
    entry = CurationEntry.objects.get(list_name="genre_additions", key="LOCAL:dub-techno-revival")
    assert entry.values["label"] == "Dub techno revival"
    rule = GenreEdgeRule.objects.get(item_id="LOCAL:dub-techno-revival")
    assert (rule.relation, rule.target_item_id, rule.action) == ("classification", "LOCAL:reggae", "assert")


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"name": ""}, "name"),
        ({"name": "   "}, "name"),
        ({"name": "x" * 257}, "name"),
        ({"name": "Reggae"}, "name"),
        ({"name": "reggae"}, "name"),
        ({"parent": uuid4()}, "parent"),
        ({"wikidata_id": "Q1"}, "wikidata_id"),
    ],
)
def test_create_refusals_write_nothing(dataset, admin, kwargs, field):
    before = _written()

    response = _create(admin, **kwargs)

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert field.replace("_i", "I") in json.dumps(response.json())
    assert _written() == before


def test_create_under_an_excluded_or_regional_parent_is_refused(dataset, admin):
    excluded = _reggae()
    Genre.objects.filter(pk=excluded.pk).update(is_excluded=True)
    regional = Genre.objects.get(genre_graph_id="LOCAL:french-reggae")
    before = _written()

    for parent in (excluded.uuid, regional.uuid):
        response = _create(admin, parent=parent)
        assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _written() == before


def test_refused_placement_drops_the_addition(dataset, admin):
    _create(admin, name="Underground side")
    upsert_admin_rule("global_genre_scene", {"item_id": "LOCAL:underground-side", "scene": "underground"}, _actor())
    before = _written()

    response = _create(admin, name="Third child")

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _written() == before


def test_post_genres_is_not_allowed(dataset, admin):
    before = _written()

    response = admin.post(reverse("genre-list"), data={"name": "Ska", "parent": str(_reggae().uuid)}, format="json")

    assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
    assert _written() == before


@pytest.mark.parametrize(
    ("taken", "name", "item_id"),
    [
        ([], "Region X", "LOCAL:genre-region-x"),
        ([], "Identity", "LOCAL:genre-identity"),
        ([], "Intersection X", "LOCAL:genre-intersection-x"),
        ([], "Combined X", "LOCAL:genre-combined-x"),
        (["LOCAL:region"], "Region", "LOCAL:genre-region"),
        (["LOCAL:lol-music", "LOCAL:lol-music-2"], "Lol Music", "LOCAL:lol-music-3"),
    ],
)
def test_minted_ids_avoid_reserved_and_taken_slugs(dataset, admin, taken, name, item_id):
    for key in taken:
        CurationEntry.objects.create(
            list_name="genre_additions",
            key=key,
            values={"is_overview": False, "label": key, "decision_id": "d", "decision_source": "s"},
            reason="r",
        )

    response = _create(admin, name=name)

    assert response.status_code == status.HTTP_201_CREATED, response.json()
    assert response.json()["itemId"] == item_id


def test_create_refuses_the_label_of_a_pending_creation(dataset, admin):
    assert _create(admin).status_code == status.HTTP_201_CREATED

    response = _create(admin, name="dub TECHNO revival")

    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.parametrize(
    ("name", "item_id"),
    [("x" * 256, "LOCAL:" + "x" * 249), ("x" * 248 + " tail", "LOCAL:" + "x" * 248)],
)
def test_long_names_get_an_id_within_the_column(dataset, admin, name, item_id):
    response = _create(admin, name=name)

    assert response.status_code == status.HTTP_201_CREATED, response.json()
    assert response.json()["itemId"] == item_id


def test_create_and_cancel_need_an_admin(dataset):
    url = reverse("curation-genre", args=["LOCAL:x"])
    anonymous = APIClient()
    assert anonymous.post(reverse("curation-genres"), data={}, format="json").status_code == 401
    assert anonymous.delete(url).status_code == 401
    curator = _client("curator")
    assert curator.post(reverse("curation-genres"), data={}, format="json").status_code == 403
    assert curator.delete(url).status_code == 403


def test_cancel_before_any_export(dataset, admin):
    before = _written()[:3]
    item_id = _create(admin).json()["itemId"]

    assert _cancel(admin, item_id).status_code == status.HTTP_204_NO_CONTENT

    assert _written()[:3] == before
    assert _cancel(admin, item_id).status_code == status.HTTP_404_NOT_FOUND


def test_cancel_refuses_an_imported_genre(dataset, admin):
    upsert_admin_rule(
        "genre_additions",
        {"item_id": "LOCAL:roots", "is_overview": False, "label": "Roots reggae"},
        _actor(),
        provenance=admin_provenance(_actor(), "genre-addition"),
    )

    response = _cancel(admin, "LOCAL:roots")

    assert response.status_code == status.HTTP_409_CONFLICT
    assert "imported" in response.json()["detail"]


def test_cancel_refuses_a_genre_other_rules_name(dataset, admin):
    item_id = _create(admin).json()["itemId"]
    GenreEdgeRule.objects.upsert("influence", item_id, "LOCAL:reggae", action="assert", reason="test", actor=_actor())
    before = _written()

    response = _cancel(admin, item_id)

    assert response.status_code == status.HTTP_409_CONFLICT
    assert _written() == before


def _export(exported_on, item_id):
    CurationExport.objects.create(exported_on=exported_on, snapshot={"genre_additions": [{"item_id": item_id}]})


def test_cancel_refuses_an_export_in_flight_but_not_an_applied_one(dataset, admin):
    item_id = _create(admin).json()["itemId"]
    state = CurationSyncState.load()
    _export("2027-01-01T00:00:00Z", item_id)

    assert _cancel(admin, item_id).status_code == status.HTTP_409_CONFLICT

    state.applied_export_on = "2027-01-01T00:00:00Z"
    state.save(update_fields=["applied_export_on"])
    assert _cancel(admin, item_id).status_code == status.HTTP_204_NO_CONTENT


def test_import_before_and_after_the_node(payload, admin):
    declare_reggae()
    original = import_graph(payload)
    item_id = _create(admin).json()["itemId"]

    # An older graph without the node, then a restore of the first revision, both still publish.
    older = json.loads(json.dumps(payload))
    older["nodes"][0]["name"] = "Reggae renamed"
    mapping = GenreGraphImport.objects.get(pk=original.revision).mapping
    updated = import_graph(older, mapping, original.revision)
    restored = restore_reference_graph(revision=original.revision, expected_revision=updated.revision)

    graph = json.loads(json.dumps(current_payload(restored)))
    graph["nodes"].append(
        {"id": item_id, "name": "Dub techno revival", "isOverview": False, "displayParentId": "LOCAL:reggae"}
    )
    graph["relations"].append(
        {
            "childId": item_id,
            "parentId": "LOCAL:reggae",
            "type": "classification",
            "provenance": {"decisionId": "new-genre", "source": "test", "rationale": "test"},
        }
    )
    mapping = {**GenreGraphImport.objects.get(pk=restored.revision).mapping, item_id: None}
    import_graph(graph, mapping, restored.revision)

    genre = Genre.objects.get(genre_graph_id=item_id)
    assert genre.wikidata_id == item_id
    assert GenreClassificationParent.objects.filter(child_id=genre.pk, parent_id=_reggae().pk).exists()
    assert admin.get(reverse("curation-export")).status_code == status.HTTP_200_OK


@pytest.mark.parametrize("write", ["declare", "cancel"])
def test_declaration_writes_wait_for_the_gate_before_the_curation_lock(dataset, admin, write):
    """A publication holds the source gate, then asks for the curation lock: a declaration waiting for the gate must
    not hold the curation lock first, or the two deadlock (the order every admin write follows)."""
    actor = _actor()
    reggae = _reggae()
    pending_id = None if write == "declare" else Genre.objects.declare_genre("Gate wait", reggae.uuid, actor)

    def operation():
        if write == "declare":
            return Genre.objects.declare_genre("Gate wait new", reggae.uuid, actor)
        return Genre.objects.cancel_declared_genre(pending_id, actor)

    params = connection.settings_dict
    with (
        psycopg.connect(
            host=params["HOST"],
            port=params["PORT"],
            dbname=params["NAME"],
            user=params["USER"],
            password=params["PASSWORD"],
        ) as holder,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        holder.execute("SELECT pg_advisory_xact_lock(%s)", [SOURCE_LOCK_KEY])
        future = pool.submit(in_connection, operation)
        try:
            deadline = monotonic() + 4
            while not holder.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE %s = ANY(pg_blocking_pids(pid)) AND NOT granted)",
                [holder.info.backend_pid],
            ).fetchone()[0]:
                assert not future.done(), future.result()
                assert monotonic() < deadline, "the write never waited for the gate"
                sleep(0.01)
            assert holder.execute("SELECT pg_try_advisory_xact_lock(%s)", [WRITE_LOCK_ID]).fetchone()[0]
        finally:
            holder.rollback()
        future.result(timeout=30)


def _pending_flags(client, item_id, list_name="genre_additions"):
    """The flag the entry carries in each response that serves it."""
    page = client.get(reverse("curation-entries", args=[list_name]), data={"q": item_id}).json()["results"]
    [entry] = [e for e in page if e["row"]["item_id"] == item_id]
    single = client.get(reverse("curation-entry", args=[list_name, entry["uuid"]])).json()
    rules = client.get(reverse("curation-rules"), data={"item_id": item_id}).json()
    [rule] = [r for r in rules["results"] if r["listName"] == list_name]
    assert all("pendingGenreCreation" not in edge for edge in rules["edges"])
    return [e["pendingGenreCreation"] for e in (entry, single, rule)]


def test_a_creation_is_pending_until_imported(dataset, admin):
    item_id = _create(admin).json()["itemId"]

    assert _pending_flags(admin, item_id) == [True, True, True]
    assert _pending_flags(admin, "LOCAL:reggae") == [False, False, False]


def test_a_creation_other_rules_name_stays_pending(dataset, admin):
    item_id = _create(admin).json()["itemId"]
    GenreEdgeRule.objects.upsert("influence", item_id, "LOCAL:reggae", action="assert", reason="test", actor=_actor())

    assert _cancel(admin, item_id).status_code == status.HTTP_409_CONFLICT
    assert _pending_flags(admin, item_id) == [True, True, True]


def test_an_overview_is_never_a_pending_creation(dataset, admin):
    CurationEntry.objects.create(
        list_name="genre_additions",
        key="LOCAL:region-nowhere",
        values={
            "item_id": "LOCAL:region-nowhere",
            "is_overview": True,
            "label": "Nowhere music",
            "decision_id": "d-nowhere",
            "decision_source": "gold",
        },
        reason="test",
    )

    page = admin.get(reverse("curation-entries", args=["genre_additions"]), data={"q": "LOCAL:region-nowhere"})

    assert [e["pendingGenreCreation"] for e in page.json()["results"]] == [False]


def test_the_entries_page_resolves_pending_creations_in_constant_queries(dataset, admin):
    url = reverse("curation-entries", args=["genre_additions"])

    def queries():
        with CaptureQueriesContext(connection) as context:
            assert admin.get(url).status_code == status.HTTP_200_OK
        return len(context.captured_queries)

    _create(admin, name="First creation")
    one = queries()
    _create(admin, name="Second creation")
    _create(admin, name="Third creation")

    assert queries() == one
