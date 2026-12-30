import pytest
from django.urls import reverse
from rest_framework import status

from grow.curation.resolutions import apply_wikidata_resolutions
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.region_map.RegionMapFile import RegionMapFile
from grow.model.region_map.RegionMapPlace import RegionMapPlace
from tests.integration.region_map.test_region_map import INDEX, RUNS, _gzip_ndjson, _index, _parts, _region
from tests.utils.AppTestCase import AppTestCase

GENRE = "Q20"
PLACE = "Q10"
ALIAS = "Q11"
UNKNOWN = "Q99"
PLACES = {PLACE: PLACE, ALIAS: PLACE}
ENTRIES = reverse("curation-entries", kwargs={"list_name": "genre_origins"})
ADDITIONS = reverse("curation-entries", kwargs={"list_name": "entity_additions"})


def _row(place_id: str, item_id: str = GENRE, reason: str = "source") -> dict:
    return {"item_id": item_id, "place_id": place_id, "reason": reason}


class TestCase(AppTestCase):
    def _sync(self, places: dict[str, str] | None) -> None:
        run_id = self.api_client.post(path=RUNS, data={"mode": "full"}).data["run_id"]
        for part, lines in enumerate(_parts(_index([_region(genres=[])]), places=places)):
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

    def _create(self, place_id: str, item_id: str = GENRE):
        return self.api_client.post(path=ENTRIES, data={"row": _row(place_id, item_id)})

    def _add(self, entity_id: str, entity_kind: str):
        row = {"entity_id": entity_id, "entity_kind": entity_kind, "reason": "source"}
        response = self.api_client.post(path=ADDITIONS, data={"row": row})
        assert response.status_code == status.HTTP_201_CREATED, response.json()
        return response

    def _alerts(self) -> list[CurationReviewItem]:
        return list(CurationReviewItem.objects.filter(reason=CurationReviewItem.Reason.UNKNOWN_ORIGIN_PLACE))


class TestGenreOriginPlaces(TestCase):
    def test_unknown_place_is_refused_on_create_and_edit(self):
        self._sync(PLACES)

        created = self._create(UNKNOWN)

        assert created.status_code == status.HTTP_400_BAD_REQUEST, created.json()
        assert "Unknown origin place Q99" in str(created.json())
        assert not CurationEntry.objects.filter(list_name="genre_origins").exists()

        entry = self._create(PLACE).json()
        edited = self.api_client.patch(
            path=f"{ENTRIES}{entry['uuid']}/", data={"row": {"place_id": UNKNOWN}}, format="json"
        )
        assert edited.status_code == status.HTTP_400_BAD_REQUEST
        assert CurationEntry.objects.get(list_name="genre_origins").key == f"{GENRE}\t{PLACE}"

    def test_former_state_city_alias_are_accepted_and_duplicates_through_an_alias_refused(self):
        self._sync({**PLACES, "Q12560": "Q12560", "Q3870": "Q3870"})

        for place in ("Q12560", "Q3870", ALIAS):
            response = self._create(place)
            assert response.status_code == status.HTTP_201_CREATED, response.json()
            assert response.json()["placeCheck"] == "known"

        duplicate = self._create(PLACE)
        assert duplicate.status_code == status.HTTP_400_BAD_REQUEST
        assert "already has an origin at this place" in str(duplicate.json())
        assert self._create(PLACE, item_id="Q21").status_code == status.HTTP_201_CREATED

    def test_editing_a_row_is_not_a_duplicate_of_itself(self):
        self._sync(PLACES)
        entry = self._create(ALIAS).json()

        edited = self.api_client.patch(
            path=f"{ENTRIES}{entry['uuid']}/", data={"row": {"reason": "better source"}}, format="json"
        )

        assert edited.status_code == status.HTTP_200_OK, edited.json()
        assert edited.json()["placeCheck"] == "known"

    def test_added_place_is_accepted_only_with_a_kind(self):
        self._sync(PLACES)
        self._add("Q50", "")

        assert self._create("Q50").status_code == status.HTTP_400_BAD_REQUEST

        self._add("Q51", "city")
        created = self._create("Q51")
        assert created.status_code == status.HTTP_201_CREATED, created.json()
        assert created.json()["placeCheck"] == "pending_addition"

    def test_without_imported_places_then_unverified(self):
        self._sync(None)

        created = self._create(UNKNOWN)

        assert created.status_code == status.HTTP_201_CREATED, created.json()
        assert created.json()["placeCheck"] == "unverified"
        assert not self._alerts()


class TestUnknownOriginAlerts(TestCase):
    def test_alert_follows_the_imported_places_even_with_the_same_index(self):
        self._sync(PLACES)
        assert self._create(ALIAS).status_code == status.HTTP_201_CREATED

        self._sync({PLACE: PLACE})
        (alert,) = self._alerts()
        assert (alert.key, alert.item_id, alert.evidence) == (
            f"{GENRE}\t{ALIAS}",
            GENRE,
            {"placeId": ALIAS, "placeStatus": "unknown"},
        )

        self._sync(PLACES)
        assert not self._alerts()

        self._sync({PLACE: PLACE})
        self._sync(None)
        assert not RegionMapPlace.objects.exists()
        assert not self._alerts()

    def test_alert_follows_additions_and_entry_deletions(self):
        self._sync(None)
        entry = self._create("Q50").json()
        self._sync(PLACES)
        assert len(self._alerts()) == 1

        addition = self._add("Q50", "city").json()
        assert not self._alerts()

        self.api_client.delete(path=f"{ADDITIONS}{addition['uuid']}/")
        assert len(self._alerts()) == 1

        self.api_client.delete(path=f"{ENTRIES}{entry['uuid']}/")
        assert not self._alerts()

    def test_alert_survives_a_wikidata_resolution_report(self):
        self._sync(None)
        self._create(UNKNOWN)
        self._sync(PLACES)

        apply_wikidata_resolutions([], [])

        assert len(self._alerts()) == 1

    def test_invalid_places_fail_the_run_and_keep_the_previous_ones(self):
        self._sync(PLACES)

        with pytest.raises(AssertionError):
            self._sync({ALIAS: PLACE})

        assert dict(RegionMapPlace.objects.values_list("identifier", "place_id")) == PLACES

    def test_places_are_not_served_with_the_index(self):
        self._sync(PLACES)

        assert "places" not in self.api_client.get(path=INDEX).json()
        assert RegionMapFile.objects.count() == 2
