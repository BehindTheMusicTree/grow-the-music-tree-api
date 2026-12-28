from contextlib import contextmanager

import psycopg
from django.db import connection
from django.urls import reverse
from rest_framework import status

from grow.curation.rows import WRITE_LOCK_ID
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from tests.integration.region_map.test_region_map import INDEX, RUNS, _gzip_ndjson, _index, _parts, _region
from tests.utils.AppTestCase import AppTestCase

GENRE = "Q11399"
PROVENANCE = {"decision_source": "gold", "reason": "testing"}
COUNTRY = "Q142"
SUBDIVISION = "Q2448"
ENTRIES = reverse("curation-entries", kwargs={"list_name": "place_anchorings"})
EXPORT = reverse("curation-export")
RESOLUTION = reverse("curation-place-anchor-resolution")
REDUNDANT = CurationReviewItem.Reason.REDUNDANT_PLACE_ANCHOR


def _row(place_id: str, item_id: str = GENRE) -> dict:
    return {"item_id": item_id, "place_id": place_id, **PROVENANCE, "decision_id": f"d-{place_id}"}


def _nested_regions(*, subdivision_inside: bool = True) -> list[dict]:
    """A country with one subdivision; `subdivision_inside=False` detaches the subdivision in a later region map."""
    country = _region(COUNTRY, genres=[], childIds=[SUBDIVISION] if subdivision_inside else [])
    subdivision = _region(SUBDIVISION, genres=[], kind="admin_unit", parentId=COUNTRY if subdivision_inside else None)
    return [country, subdivision]


@contextmanager
def _held_write_lock():
    settings = connection.settings_dict
    holder = psycopg.connect(
        host=settings["HOST"],
        port=settings["PORT"],
        dbname=settings["NAME"],
        user=settings["USER"],
        password=settings["PASSWORD"],
    )
    try:
        # A publication of the region map holds this lock until its transaction ends.
        holder.execute("SELECT pg_advisory_xact_lock(%s)", [WRITE_LOCK_ID])
        yield
    finally:
        holder.rollback()
        holder.close()


class TestCase(AppTestCase):
    def _sync(self, regions: list[dict]) -> None:
        run_id = self.api_client.post(path=RUNS, data={"mode": "full"}).data["run_id"]
        for part, lines in enumerate(_parts(_index(regions))):
            response = self.api_client.put(
                path=f"{RUNS}{run_id}/parts/{part}/",
                data=_gzip_ndjson(lines),
                format=None,
                content_type="application/x-ndjson",
                HTTP_CONTENT_ENCODING="gzip",
            )
            assert response.status_code == status.HTTP_200_OK, response.content
        response = self.api_client.post(path=f"{RUNS}{run_id}/commit/")
        assert response.status_code == status.HTTP_202_ACCEPTED
        task = self.api_client.get(path=INDEX + f"import/{response.data['task_id']}/status/")
        assert task.data["status"] == "success", task.data

    def _anchor(self, place_id: str, item_id: str = GENRE):
        return self.api_client.post(path=ENTRIES, data={"row": _row(place_id, item_id)})

    def _redundant_alerts(self) -> list[CurationReviewItem]:
        return list(CurationReviewItem.objects.filter(reason=REDUNDANT).order_by("key"))


class TestPlaceAnchoringWrites(TestCase):
    def test_create_then_201_and_exported_row(self):
        self._sync(_nested_regions())

        response = self._anchor(COUNTRY)

        assert response.status_code == status.HTTP_201_CREATED
        row = _row(COUNTRY)
        assert self.api_client.get(path=EXPORT).json()["place_anchorings"] == [row]

    def test_unknown_place_then_400(self):
        self._sync(_nested_regions())

        response = self._anchor("Q999999991")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Unknown place Q999999991" in str(response.json())

    def test_without_region_map_then_400(self):
        response = self._anchor(COUNTRY)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "No region map imported yet" in str(response.json())

    def test_subdivision_after_country_reports_country_as_redundant_at_write(self):
        self._sync(_nested_regions())
        assert self._anchor(COUNTRY).status_code == status.HTTP_201_CREATED

        response = self._anchor(SUBDIVISION)

        assert response.status_code == status.HTTP_201_CREATED, response.json()
        resolution = response.json()["placeAnchorResolution"]
        assert resolution["targets"] == [
            {"placeId": SUBDIVISION, "overviewId": None, "generated": True, "curated": True}
        ]
        assert resolution["redundant"] == [{"placeId": COUNTRY, "keptPlaceIds": [SUBDIVISION], "curated": True}]

    def test_nested_curated_anchors_report_one_redundant_alert_then_it_disappears_on_reimport(self):
        self._sync(_nested_regions())
        self._anchor(COUNTRY)
        self._anchor(SUBDIVISION)

        (alert,) = self._redundant_alerts()
        assert (alert.key, alert.item_id, alert.column) == (f"{GENRE}\t{COUNTRY}", GENRE, "item_id")
        assert alert.evidence == {"placeId": COUNTRY, "keptPlaceIds": [SUBDIVISION], "curated": True}

        self._sync(_nested_regions(subdivision_inside=False))

        assert self._redundant_alerts() == []

    def test_removed_place_stays_in_review_without_blocking_preview_or_write(self):
        self._sync(_nested_regions())
        assert self._anchor(SUBDIVISION).status_code == status.HTTP_201_CREATED
        self._sync([_region(COUNTRY, genres=[])])

        preview = self.api_client.get(path=RESOLUTION, data={"item_id": GENRE, "place_id": COUNTRY})
        assert preview.status_code == status.HTTP_200_OK
        assert [target["placeId"] for target in preview.json()["targets"]] == [COUNTRY]
        response = self._anchor(COUNTRY)
        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["placeAnchorResolution"] == preview.json()
        assert CurationReviewItem.objects.filter(
            reason=CurationReviewItem.Reason.UNKNOWN_PLACE_ANCHOR, key=f"{GENRE}\t{SUBDIVISION}"
        ).exists()

    def test_write_held_by_another_session_answers_503_and_writes_nothing(self):
        with _held_write_lock():
            response = self._anchor(COUNTRY)

        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert "curation_busy" in response.content.decode()
        assert not CurationEntry.objects.filter(list_name="place_anchorings").exists()

    def test_edge_write_held_by_another_session_answers_503_and_writes_nothing(self):
        payload = {"itemId": GENRE, "relation": "classification", "targetItemId": COUNTRY, "action": "assert"}
        rules_before = GenreEdgeRule.objects.count()
        with _held_write_lock():
            response = self.api_client.post(path=reverse("curation-edges"), data=payload)

        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert "curation_busy" in response.content.decode()
        assert GenreEdgeRule.objects.count() == rules_before

    def _edge_rule(self) -> GenreEdgeRule:
        # Not through the API: a write here would hold the write lock in this transaction, and the holder session
        # could never take it.
        GenreEdgeRule.objects.bulk_create(
            [GenreEdgeRule(relation="classification", item_id=GENRE, target_item_id=COUNTRY, action="assert")]
        )
        return GenreEdgeRule.objects.get(item_id=GENRE, target_item_id=COUNTRY)

    def test_edge_patch_held_by_another_session_answers_503_and_changes_nothing(self):
        rule = self._edge_rule()
        reason = rule.reason
        with _held_write_lock():
            response = self.api_client.patch(
                path=reverse("curation-edge", args=[rule.uuid]), data={"reason": "changed"}
            )

        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert "curation_busy" in response.content.decode()
        rule.refresh_from_db()
        assert rule.reason == reason

    def test_edge_delete_held_by_another_session_answers_503_and_deletes_nothing(self):
        rule = self._edge_rule()
        with _held_write_lock():
            response = self.api_client.delete(path=reverse("curation-edge", args=[rule.uuid]))

        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert "curation_busy" in response.content.decode()
        assert GenreEdgeRule.objects.filter(pk=rule.pk).exists()

    def test_regional_anchorings_creation_is_frozen(self):
        self._sync(_nested_regions())
        row = {"item_id": GENRE, "overview_item_id": "LOCAL:x", **PROVENANCE, "decision_id": "d-frozen"}

        response = self.api_client.post(
            path=reverse("curation-entries", kwargs={"list_name": "regional_anchorings"}), data={"row": row}
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Frozen" in str(response.json())

    def test_regional_anchorings_deletion_is_frozen(self):
        entry = CurationEntry.objects.create(
            list_name="regional_anchorings",
            key=f"{GENRE}\tLOCAL:x",
            values={"decision_id": "d-frozen", "decision_source": "gold"},
            reason="testing",
        )
        url = reverse("curation-entry", kwargs={"list_name": "regional_anchorings", "uuid": entry.uuid})

        response = self.api_client.delete(path=url)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Frozen" in str(response.json())
        assert CurationEntry.objects.filter(pk=entry.pk).exists()


class TestPlaceAnchorResolutionPreview(TestCase):
    def test_preview_adds_the_place_as_curated_without_writing_it(self):
        self._sync(_nested_regions())
        self._anchor(COUNTRY)

        body = self.api_client.get(path=RESOLUTION, data={"item_id": GENRE, "place_id": SUBDIVISION}).json()

        assert [target["placeId"] for target in body["targets"]] == [SUBDIVISION]
        assert body["redundant"][0]["placeId"] == COUNTRY
        assert self.api_client.get(path=EXPORT).json()["place_anchorings"] == [_row(COUNTRY)]
