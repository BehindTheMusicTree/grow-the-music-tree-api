import json

import pytest
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient
from the_music_tree_grow_contracts import canonical_bytes, digest, first_error, reference_edition_errors

from grow.reference import service
from grow.reference.errors import ReferenceCode
from grow.reference.models import Changeset, ReferenceContent, RegionEdition
from grow.view.reference import ERROR_STATUS
from tests.integration.reference import fakes
from tests.integration.reference.fakes import G1, GENRE, PLACE, Q1
from tests.utils.AppApiClient import AppApiClient

pytestmark = pytest.mark.django_db

BASE = "/v1/reference/"
CHANGESETS = f"{BASE}changesets/"
R12 = {"regionEdition": 12, "genreEdition": 58}
R13 = {"regionEdition": 13, "genreEdition": 59}


def key_client(key):
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=key)
    return client


@pytest.fixture
def api(seeded):
    return key_client(settings.CURATION_API_KEY)


@pytest.fixture
def admin(seeded):
    return AppApiClient()


@pytest.fixture
def pipeline(seeded):
    return key_client(settings.PIPELINE_API_KEY)


def change(value, object_type=PLACE, object_id="Q1"):
    return {"objectType": object_type, "objectId": object_id, "value": value}


def body(*changes, base=R12, **extra):
    return {"reason": "review", "base": base, "changes": list(changes), **extra}


def end(value):
    return change({**Q1, "end": value})


def create(client, *changes, **kwargs):
    response = client.post(CHANGESETS, body(*changes, **kwargs), format="json")
    assert response.status_code == 201, response.content
    return response.json()


def url(changeset, action=""):
    return f"{CHANGESETS}{changeset['uuid']}/{action}"


def publish(client, changeset):
    return client.post(url(changeset, "publish/"), {"contentSha256": changeset["contentSha256"]}, format="json")


def assert_refused(response, status, code, **extra):
    assert (response.status_code, response.json()) == (status, {"code": code, **extra})


def test_create_preview_publish_then_read_the_editions(api, pipeline):
    changeset = create(api, end(1920))
    assert changeset["base"] == R12
    assert changeset["author"] and changeset["publishedBy"] is None
    assert changeset["revisions"] == [
        {"objectType": PLACE, "objectId": "Q1", "before": Q1, "after": {**Q1, "end": 1920}}
    ]

    preview = api.get(url(changeset, "preview/")).json()
    assert preview == {
        "contentSha256": changeset["contentSha256"],
        "conflicts": [],
        "problems": [],
        "touched": [{"objectType": PLACE, "objectId": "Q1"}],
        "songsTouched": 0,
        "regionChanges": True,
        "genreChanges": True,
    }

    assert publish(api, changeset).json() == {"regionEdition": 13, "genreEdition": 59}
    detail = api.get(url(changeset)).json()
    assert (detail["status"], detail["regionEdition"], detail["genreEdition"]) == ("published", 13, 59)

    page = pipeline.get(f"{BASE}editions/regions/").json()
    assert [(e["number"], e["isCurrent"]) for e in page["results"]] == [(13, True), (12, False)]
    genre = pipeline.get(f"{BASE}editions/genres/59/").json()
    assert genre["regionEdition"] == {"number": 13, "sha256": page["results"][0]["sha256"]}
    assert genre["licenses"] == fakes.GENRE_LICENSES


def test_an_invalid_publication_writes_nothing(api):
    changeset = create(api, change({**Q1, "status": "retired", "replacedBy": None, "retirementReason": "withdrawn"}))

    problems = [{"code": "place_cited_by_genre", "objectType": PLACE, "objectId": "Q1", "details": {"genres": ["g1"]}}]
    assert_refused(publish(api, changeset), 400, "reference_invalid", problems=problems)
    assert RegionEdition.objects.count() == 1


def test_a_conflict_is_resolved_by_rebasing(api):
    first, second = create(api, end(1920)), create(api, end(1921))
    assert publish(api, first).status_code == 200

    conflict = {
        "objectType": PLACE,
        "objectId": "Q1",
        "base": Q1,
        "current": {**Q1, "end": 1920},
        "proposed": {**Q1, "end": 1921},
    }
    assert_refused(publish(api, second), 409, "edition_conflict", conflicts=[conflict])

    updated = api.put(url(second), body(end(1921), base=R13, contentSha256=second["contentSha256"]), format="json")
    assert updated.status_code == 200, updated.content
    assert publish(api, updated.json()).json() == {"regionEdition": 14, "genreEdition": 60}


def test_a_draft_on_an_old_base_does_not_overwrite(api):
    assert publish(api, create(api, end(1920))).status_code == 200

    late = create(api, end(1921), base=R12)

    assert api.get(url(late, "preview/")).json()["conflicts"]


def test_an_update_after_the_preview_stops_the_publication(api):
    changeset = create(api, end(1920))
    api.put(url(changeset), body(end(1921), contentSha256=changeset["contentSha256"]), format="json")

    assert_refused(publish(api, changeset), 409, "changeset_changed")
    stale = body(end(1922), contentSha256=changeset["contentSha256"])
    assert_refused(api.put(url(changeset), stale, format="json"), 409, "changeset_changed")


def test_a_rebased_revert_keeps_the_conflict(api):
    first = create(api, end(1920))
    publish(api, first)
    publish(api, create(api, end(1921), base=R13))

    response = api.post(url(first, "revert/"))
    assert response.status_code == 201, response.content
    revert = response.json()
    assert (revert["origin"], revert["reverts"], revert["base"]) == ("revert", first["uuid"], R13)

    put = body(change(Q1), base=revert["base"], contentSha256=revert["contentSha256"])
    updated = api.put(url(revert), put, format="json").json()
    assert publish(api, updated).json()["code"] == "edition_conflict"


def test_abandon_closes_a_draft(api):
    changeset = create(api, end(1920))

    assert api.post(url(changeset, "abandon/")).json()["status"] == "abandoned"
    assert_refused(publish(api, changeset), 409, "changeset_not_draft")
    assert_refused(api.get(url(changeset, "preview/")), 409, "changeset_not_draft")


def test_list_is_newest_first_filtered_and_in_constant_queries(api):
    def queries():
        with CaptureQueriesContext(connection) as context:
            api.get(CHANGESETS)
        return len(context)

    first = create(api, end(1920))
    before = queries()
    second = create(api, end(1921))
    assert queries() == before

    drafts = api.get(f"{CHANGESETS}?status=draft").json()
    assert [c["uuid"] for c in drafts["results"]] == [second["uuid"], first["uuid"]]
    assert drafts["results"][0]["revisionCount"] == 1
    assert "revisions" not in drafts["results"][0]
    assert api.get(f"{CHANGESETS}?status=closed").status_code == 400


def test_edition_list_queries_are_constant(api, pipeline):
    def queries():
        with CaptureQueriesContext(connection) as context:
            pipeline.get(f"{BASE}editions/genres/")
        return len(context)

    before = queries()
    publish(api, create(api, end(1920)))
    assert queries() == before


@pytest.mark.parametrize(
    "payload",
    [
        body(end(1920), extra=1),
        body(end(1920), end(1921)),
        body(end(1920), origin="import"),
        body({**end(1920), "extra": 1}),
        body(end(1920), base={"regionEdition": 12}),
        {"reason": "r", "changes": [end(1920)]},
        [],
    ],
)
def test_malformed_bodies_are_refused(api, payload):
    response = api.post(CHANGESETS, payload, format="json")

    assert response.status_code == 400
    assert response.json().keys() == {"code", "message"}
    assert response.json()["code"] == "invalid_value"
    assert Changeset.objects.filter(status="draft").count() == 0


def test_unreadable_json_is_refused(api):
    response = api.post(CHANGESETS, "{", content_type="application/json")

    assert (response.status_code, response.json()["code"]) == (400, "invalid_value")


def test_service_refusals_are_coded(api):
    def post(payload):
        return api.post(CHANGESETS, payload, format="json")

    assert_refused(post(body(change(Q1, object_type="other"))), 400, "unknown_object_type")
    assert_refused(post(body(end(1.5))), 400, "invalid_value")
    assert_refused(post(body()), 400, "empty_changeset")
    assert_refused(post(body(end(1920), base={**R12, "genreEdition": 99})), 400, "unknown_base_edition")


def test_every_code_has_a_status():
    assert set(ERROR_STATUS) == set(ReferenceCode)


def test_an_import_changeset_is_not_editable(api, actor):
    changeset = Changeset.objects.create(reason="seed", origin="import", status="draft")
    changeset_url = f"{CHANGESETS}{changeset.uuid}/"
    sha = {"contentSha256": service.revisions_sha256([])}

    for response in (
        api.put(changeset_url, body(end(1920), **sha), format="json"),
        api.post(f"{changeset_url}publish/", sha, format="json"),
        api.post(f"{changeset_url}abandon/"),
    ):
        assert_refused(response, 409, "import_not_editable")


def test_permissions(api, admin, pipeline):
    changeset = create(api, end(1920))
    anonymous = APIClient()

    for path in (CHANGESETS, url(changeset), url(changeset, "export/"), f"{BASE}editions/regions/"):
        assert anonymous.get(path).status_code == 401
    assert admin.get(CHANGESETS).status_code == 200
    assert admin.get(f"{BASE}editions/regions/").status_code == 200
    assert pipeline.get(CHANGESETS).status_code == 403
    assert pipeline.get(url(changeset)).status_code == 403
    assert publish(pipeline, changeset).status_code == 403
    assert pipeline.get(f"{BASE}editions/genres/58/export/").status_code == 200


def test_unknown_resources_are_not_found(api):
    for path in (
        f"{CHANGESETS}0199d2a4-7b1e-7000-8000-000000000001/",
        f"{BASE}editions/regions/99/",
        f"{BASE}editions/regions/99/export/",
        f"{BASE}editions/tags/",
    ):
        assert api.get(path).status_code == 404


def test_edition_export_matches_the_contract(api, pipeline):
    accents = {**Q1, "status": "retired", "replacedBy": "Q2", "retirementReason": "fusionné", "name": "Évry 東京"}
    publish(api, create(api, change(accents), change({**G1, "places": ["Q2"]}, GENRE, "g1")))

    for path, number, region in (("regions", 13, None), ("genres", 59, 13)):
        response = pipeline.get(f"{BASE}editions/{path}/{number}/export/")
        assert response["Content-Type"] == "application/json"
        document = json.loads(response.content)
        assert first_error("reference_edition", document) is None
        assert reference_edition_errors(document) == []
        assert digest(canonical_bytes(document["content"])) == document["sha256"]
        assert document["environment"] == "local"
        assert (document["regionEdition"] or {}).get("number") == region
    document = pipeline.get(f"{BASE}editions/regions/13/export/").json()
    assert document["content"][PLACE]["Q1"] == accents


def test_changeset_export_matches_the_contract(api):
    changeset = create(api, end(1920))

    document = api.get(url(changeset, "export/")).json()

    assert first_error("changeset", document) is None
    assert document == {"schemaVersion": 1, "environment": "local", **changeset}


def test_a_corrupted_content_exports_nothing(pipeline):
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(
            f"UPDATE {ReferenceContent._meta.db_table} SET sha256 = %s WHERE sha256 = %s",
            ["0" * 64, RegionEdition.objects.get(number=12).content_id],
        )
        cursor.execute("UPDATE grow_region_edition SET content_id = %s", ["0" * 64])

    response = pipeline.get(f"{BASE}editions/regions/12/export/")

    assert response.status_code == 500
    assert b"content" not in response.content


def test_no_response_carries_the_google_subject(admin):
    changeset = create(admin, end(1920))
    responses = [
        admin.get(CHANGESETS),
        admin.get(url(changeset)),
        admin.get(url(changeset, "export/")),
        publish(admin, changeset),
        admin.get(url(changeset)),
        admin.get(f"{BASE}editions/regions/13/export/"),
    ]

    for response in responses:
        assert response.status_code == 200
        assert settings.ADMIN_GOOGLE_SUB.encode() not in response.content
    assert responses[-2].json()["publishedBy"] == "admin"


@pytest.mark.django_db(transaction=True)
def test_a_held_lock_answers_503(fake_domains, curation_bot):
    fakes.seed()
    api = key_client(settings.CURATION_API_KEY)
    changeset = create(api, end(1920))
    other = connection.copy()
    try:
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute("SELECT * FROM grow_reference_changeset WHERE uuid = %s FOR UPDATE", [changeset["uuid"]])
        assert publish(api, changeset).status_code == 503
    finally:
        other.rollback()
        other.close()
