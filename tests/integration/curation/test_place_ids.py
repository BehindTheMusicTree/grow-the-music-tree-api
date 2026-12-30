import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.reference.models import PlaceRedirect
from tests.integration.region_map.test_region_map import INDEX, RUNS, _gzip_ndjson, _index, _parts, _region
from tests.utils.AppTestCase import AppTestCase
from tests.utils.openapi import assert_response_matches_schema

GENRE = "Q11399"
OTHER_GENRE = "Q20"
COUNTRY = "Q142"
SUBDIVISION = "Q2448"
SPLIT = "Q884@1910"
OLD = "Q1"
RETIRED = "Q2"
UNKNOWN = "Q999999991"
REDIRECTS = [(OLD, COUNTRY), ("Q1@1800", COUNTRY), ("Q884", SPLIT)]
RESOLVE = reverse("region-map-resolve")
EXPORT = reverse("curation-export")
PREVIEW = reverse("curation-place-anchor-resolution")
PLACE_REASONS = (
    CurationReviewItem.Reason.UNKNOWN_PLACE_ANCHOR,
    CurationReviewItem.Reason.UNKNOWN_ORIGIN_PLACE,
    CurationReviewItem.Reason.PLACE_REDIRECT_CONFLICT,
)


def _entries_url(list_name: str) -> str:
    return reverse("curation-entries", kwargs={"list_name": list_name})


def _anchoring(place_id: str, item_id: str = GENRE) -> dict:
    return {
        "item_id": item_id,
        "place_id": place_id,
        "decision_id": f"d-{item_id}-{place_id}",
        "decision_source": "gold",
        "reason": "testing",
    }


def _origin(place_id: str, item_id: str = GENRE) -> dict:
    return {"item_id": item_id, "place_id": place_id, "reason": "testing"}


def _target(place_id: str, target_item_id: str) -> dict:
    return {"item_id": GENRE, "place_id": place_id, "target_item_id": target_item_id, "reason": "testing"}


def _redirect(old_id: str, place_id: str | None) -> None:
    PlaceRedirect.objects.create(old_id=old_id, place_id=place_id, reason="merged upstream")


class PlaceIdTestCase(AppTestCase):
    def _sync(self, *places: str, table: dict[str, str] | None = None) -> None:
        """Imports a region map drawing `places`, `SUBDIVISION` inside `COUNTRY` when both are drawn."""
        nested = {COUNTRY, SUBDIVISION} <= set(places)
        regions = []
        for place in places:
            overrides: dict = {}
            if nested and place == COUNTRY:
                overrides = {"childIds": [SUBDIVISION]}
            elif nested and place == SUBDIVISION:
                overrides = {"kind": "admin_unit", "parentId": COUNTRY}
            regions.append(_region(place, genres=[], **overrides))
        run_id = self.api_client.post(path=RUNS, data={"mode": "full"}).data["run_id"]
        for part, lines in enumerate(_parts(_index(regions), places=table)):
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

    def _post(self, list_name: str, row: dict):
        return self.api_client.post(path=_entries_url(list_name), data={"row": row}, format="json")

    def _write(self, list_name: str, row: dict) -> dict:
        response = self._post(list_name, row)
        assert response.status_code == status.HTTP_201_CREATED, response.json()
        return response.json()

    def _export(self, list_name: str) -> list[dict]:
        return self.api_client.get(path=EXPORT).json()[list_name]

    def _alerts(self, *reasons: str) -> list[CurationReviewItem]:
        return list(CurationReviewItem.objects.filter(reason__in=reasons).order_by("key"))


class TestResolveEndpoint(PlaceIdTestCase):
    def setUp(self):
        super().setUp()
        self.public = APIClient()

    def _resolve(self, place_id: str):
        response = self.public.get(RESOLVE, {"id": place_id})
        assert_response_matches_schema(response, RESOLVE)
        return response

    def test_current_redirected_retired_and_unknown(self):
        self._sync(COUNTRY, SPLIT)
        for old_id, place_id in [("ne:123", COUNTRY), *REDIRECTS]:
            _redirect(old_id, place_id)
        _redirect(RETIRED, None)

        for old_id, place_id in [("ne:123", COUNTRY), *REDIRECTS]:
            assert self._resolve(old_id).json() == {"id": old_id, "status": "redirected", "placeId": place_id}
        assert self._resolve(COUNTRY).json() == {"id": COUNTRY, "status": "current", "placeId": COUNTRY}
        retired = self._resolve(RETIRED)
        assert retired.json() == {"id": RETIRED, "status": "retired", "placeId": None}
        assert retired["Cache-Control"] == "no-cache"
        unknown = self._resolve(UNKNOWN)
        assert unknown.status_code == status.HTTP_404_NOT_FOUND
        assert unknown.json() == {"detail": "Unknown place."}

    def test_the_current_map_wins_over_a_redirect(self):
        self._sync(OLD, COUNTRY)
        _redirect(OLD, COUNTRY)

        assert self._resolve(OLD).json() == {"id": OLD, "status": "current", "placeId": OLD}

    def test_without_id_or_too_long_then_400(self):
        for query in ({}, {"id": ""}, {"id": "Q" * 256}):
            response = self.public.get(RESOLVE, query)
            assert response.status_code == status.HTTP_400_BAD_REQUEST, query


class TestCuratedPlaces(PlaceIdTestCase):
    def test_old_ids_are_accepted_exported_current_and_raise_no_alert(self):
        for old_id, place_id in REDIRECTS:
            with self.subTest(old_id=old_id):
                # Only the lists written here: the rest of the seeded rule set must stay, or the export is refused.
                CurationEntry.objects.filter(list_name__in=("place_anchorings", "genre_origins")).delete()
                PlaceRedirect.objects.all().delete()
                self._sync(COUNTRY, SPLIT, table={COUNTRY: COUNTRY, SPLIT: SPLIT})
                _redirect(old_id, place_id)
                resolution = {"status": "redirected", "placeId": place_id, "reason": None}

                anchoring = self._write("place_anchorings", _anchoring(old_id))
                origin = self._write("genre_origins", _origin(old_id))

                assert anchoring["row"]["place_id"] == old_id
                assert anchoring["placeResolution"] == resolution
                assert origin["placeCheck"] == "known"
                assert origin["placeResolution"] == resolution
                assert [row["place_id"] for row in self._export("place_anchorings")] == [place_id]
                assert [row["place_id"] for row in self._export("genre_origins")] == [place_id]
                assert not self._alerts(*PLACE_REASONS)

    def test_rows_written_before_the_redirect_follow_it_on_the_next_import(self):
        self._sync(OLD, COUNTRY, table={OLD: OLD, COUNTRY: COUNTRY})
        self._write("place_anchorings", _anchoring(OLD))
        self._write("genre_origins", _origin(OLD))
        _redirect(OLD, COUNTRY)

        self._sync(COUNTRY, table={COUNTRY: COUNTRY})

        assert not self._alerts(*PLACE_REASONS)
        assert [row["place_id"] for row in self._export("genre_origins")] == [COUNTRY]

    def test_two_rows_of_one_place_are_one_anchor_with_one_alert(self):
        self._sync(OLD, COUNTRY, SUBDIVISION)
        for place in (OLD, COUNTRY, SUBDIVISION):
            self._write("place_anchorings", _anchoring(place))
        _redirect(OLD, COUNTRY)

        self._sync(COUNTRY, SUBDIVISION)

        (alert,) = self._alerts(CurationReviewItem.Reason.REDUNDANT_PLACE_ANCHOR)
        assert (alert.key, alert.evidence["placeId"]) == (f"{GENRE}\t{COUNTRY}", COUNTRY)
        rows = {row["place_id"]: row["decision_id"] for row in self._export("place_anchorings")}
        assert rows == {COUNTRY: f"d-{GENRE}-{COUNTRY}", SUBDIVISION: f"d-{GENRE}-{SUBDIVISION}"}
        preview = self.api_client.get(path=PREVIEW, data={"item_id": GENRE, "place_id": OLD}).json()
        assert [target["placeId"] for target in preview["targets"]] == [SUBDIVISION]

    def test_a_second_row_of_a_resolved_place_is_refused(self):
        self._sync(COUNTRY, table={COUNTRY: COUNTRY})
        _redirect(OLD, COUNTRY)
        rows = {
            "place_anchorings": (_anchoring(OLD), _anchoring(COUNTRY), "already names this place"),
            "combined_genre_targets": (_target(OLD, "Q30"), _target(COUNTRY, "Q31"), "already names this place"),
            "genre_origins": (_origin(OLD), _origin(COUNTRY), "already has an origin at this place"),
        }
        for list_name, (first, second, message) in rows.items():
            with self.subTest(list_name=list_name):
                self._write(list_name, first)

                response = self._post(list_name, second)

                assert response.status_code == status.HTTP_400_BAD_REQUEST, response.json()
                assert message in str(response.json())

    def test_conflicting_combined_targets_keep_the_current_id_row_and_report_the_other(self):
        self._sync(OLD, COUNTRY)
        self._write("combined_genre_targets", _target(OLD, "Q30"))
        self._write("combined_genre_targets", _target(COUNTRY, "Q31"))
        _redirect(OLD, COUNTRY)

        self._sync(COUNTRY)

        (alert,) = self._alerts(CurationReviewItem.Reason.PLACE_REDIRECT_CONFLICT)
        assert alert.key == f"{GENRE}\t{OLD}"
        assert alert.evidence == {"placeId": OLD, "keptKey": f"{GENRE}\t{COUNTRY}"}
        assert self._export("combined_genre_targets") == [_target(COUNTRY, "Q31")]

    def test_a_review_item_on_the_current_id_skips_the_row_holding_another_value(self):
        self._sync(OLD, COUNTRY)
        self._write("combined_genre_targets", _target(OLD, "Q30"))
        self._write("combined_genre_targets", _target(COUNTRY, "Q31"))
        _redirect(OLD, COUNTRY)
        self._sync(COUNTRY)
        item = {
            "list": "combined_genre_targets",
            "key": f"{GENRE}\t{COUNTRY}",
            "column": "target_item_id",
            "item_id": "Q31",
            "reason": "missing",
        }

        response = self.api_client.post(
            path=reverse("curation-wikidata-resolutions"), data={"remaps": [], "review": [item]}, format="json"
        )

        assert response.status_code == status.HTTP_200_OK, response.json()
        assert [alert.key for alert in self._alerts(CurationReviewItem.Reason.MISSING)] == [item["key"]]

    def test_retired_and_unknown_places_are_told_apart(self):
        self._sync(COUNTRY, RETIRED, table={COUNTRY: COUNTRY, RETIRED: RETIRED})
        self._write("place_anchorings", _anchoring(RETIRED))
        self._write("place_anchorings", _anchoring(RETIRED, OTHER_GENRE))
        _redirect(RETIRED, None)
        CurationEntry.objects.create(list_name="genre_origins", key=f"{GENRE}\t{UNKNOWN}", values={}, reason="testing")

        self._sync(COUNTRY, table={COUNTRY: COUNTRY})

        anchors = self._alerts(CurationReviewItem.Reason.UNKNOWN_PLACE_ANCHOR)
        assert [alert.evidence["placeStatus"] for alert in anchors] == ["retired", "retired"]
        (origin,) = self._alerts(CurationReviewItem.Reason.UNKNOWN_ORIGIN_PLACE)
        assert origin.evidence == {"placeId": UNKNOWN, "placeStatus": "unknown"}
        for place, message in ((RETIRED, "is retired: merged upstream"), (UNKNOWN, f"Unknown place {UNKNOWN}")):
            response = self._post("combined_genre_targets", _target(place, "Q30"))
            assert response.status_code == status.HTTP_400_BAD_REQUEST
            assert message in str(response.json())

    def test_a_retired_place_the_places_table_still_lists_stays_a_known_origin(self):
        self._sync(COUNTRY, table={COUNTRY: COUNTRY, RETIRED: RETIRED})
        _redirect(RETIRED, None)

        origin = self._write("genre_origins", _origin(RETIRED))

        assert origin["placeCheck"] == "known"
        assert origin["placeResolution"]["status"] == "retired"
        assert not self._alerts(CurationReviewItem.Reason.UNKNOWN_ORIGIN_PLACE)

    def test_a_wikidata_remap_reported_on_the_current_id_rewrites_every_stored_row(self):
        old, new = "Q999999900", "Q999999901"
        self._sync(OLD, COUNTRY)
        self._write("place_anchorings", _anchoring(OLD, old))
        self._write("place_anchorings", _anchoring(COUNTRY, old))
        _redirect(OLD, COUNTRY)
        self._sync(COUNTRY)
        remap = {"list": "place_anchorings", "key": f"{old}\t{COUNTRY}", "column": "item_id", "from": old, "to": new}

        response = self.api_client.post(
            path=reverse("curation-wikidata-resolutions"), data={"remaps": [remap], "review": []}, format="json"
        )

        assert response.json()["remappedCount"] == 2, response.json()
        keys = set(CurationEntry.objects.filter(list_name="place_anchorings").values_list("key", flat=True))
        assert keys == {f"{new}\t{OLD}", f"{new}\t{COUNTRY}"}

    def test_a_page_of_entries_resolves_in_a_constant_number_of_queries(self):
        self._sync(COUNTRY)
        for index in range(1, 4):
            _redirect(f"Q70{index}", COUNTRY)
        self._write("place_anchorings", _anchoring("Q701", "Q21"))

        def queries() -> int:
            with CaptureQueriesContext(connection) as context:
                response = self.api_client.get(path=_entries_url("place_anchorings"))
            assert response.status_code == status.HTTP_200_OK
            return len(context)

        one = queries()
        self._write("place_anchorings", _anchoring("Q702", "Q22"))
        self._write("place_anchorings", _anchoring("Q703", "Q23"))

        assert queries() == one


@pytest.mark.parametrize("place_id", ["ne:123", "Q1@1800"])
def test_a_resolution_without_region_map_or_redirect_is_unknown(db, place_id):
    response = APIClient().get(RESOLVE, {"id": place_id})

    assert response.status_code == status.HTTP_404_NOT_FOUND
