from unittest.mock import patch

from django.conf import settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from grow.model.curation.CurationEntry import CurationEntry
from tests.integration.curation.test_place_anchorings import COUNTRY, SUBDIVISION, TestCase
from tests.integration.region_map.test_region_map import _member, _region

PERIODS = "identity_periods"
PLACES = "identity_places"
LANGUAGES = "identity_languages"
FRANCO = "identity:franco@main"
EXPORT = reverse("curation-export")
ENDED = "Q33946"


def _period(period_id: str = FRANCO, **values: str) -> dict:
    return {
        "period_id": period_id,
        "label": "Francophonie",
        "adjective": "Francophone",
        "kind": "linguistic",
        "definition": "Places where French is spoken",
        "start_year": "",
        "end_year": "",
        "overview_item_id": "",
        "source": "testing",
        "reason": "testing",
        **values,
    }


def _place(place_id: str = COUNTRY, period_id: str = FRANCO) -> dict:
    return {"period_id": period_id, "place_id": place_id, "reason": "testing"}


def _language(language_code: str = "fra", period_id: str = FRANCO) -> dict:
    return {"period_id": period_id, "language_code": language_code, "reason": "testing"}


class IdentityTestCase(TestCase):
    def setUp(self):
        super().setUp()
        self._sync(
            [
                _region(COUNTRY, genres=[], childIds=[SUBDIVISION]),
                _region(SUBDIVISION, genres=[], kind="admin_unit", parentId=COUNTRY),
                _region(
                    ENDED, genres=[], childIds=[], startYear=1918, endYear=1992, members=[_member(ENDED, 1918, 1992)]
                ),
            ]
        )

    def _post(self, list_name: str, row: dict):
        return self.api_client.post(
            path=reverse("curation-entries", kwargs={"list_name": list_name}), data={"row": row}, format="json"
        )

    def _url(self, list_name: str, response) -> str:
        return reverse("curation-entry", kwargs={"list_name": list_name, "uuid": response.json()["uuid"]})

    def _assert_refused(self, response, text: str) -> None:
        assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content
        assert text in str(response.json()), response.json()


class TestIdentityRegistryWrites(IdentityTestCase):
    def test_create_then_exported(self):
        assert self._post(PERIODS, _period()).status_code == status.HTTP_201_CREATED
        assert self._post(PLACES, _place()).status_code == status.HTTP_201_CREATED

        export = self.api_client.get(path=EXPORT).json()

        assert export[PERIODS] == [_period()]
        assert export[PLACES] == [_place()]

    def test_unknown_place_then_refused(self):
        self._post(PERIODS, _period())

        self._assert_refused(self._post(PLACES, _place("Q1")), "Unknown place Q1")

    def test_unknown_period_then_refused(self):
        self._assert_refused(self._post(PLACES, _place()), "unknown periods")

    def test_place_outside_the_period_then_refused(self):
        self._post(PERIODS, _period(start_year="1992"))

        self._assert_refused(self._post(PLACES, _place(ENDED)), "does not exist during")

    def test_years_changed_to_exclude_an_associated_place_then_refused(self):
        period = self._post(PERIODS, _period())
        self._post(PLACES, _place(ENDED))

        response = self.api_client.patch(
            path=self._url(PERIODS, period), data={"row": {"start_year": "1992"}}, format="json"
        )

        self._assert_refused(response, "does not exist during")

    def test_unknown_overview_then_refused(self):
        self._assert_refused(self._post(PERIODS, _period(overview_item_id="Q1")), "not a known overview")

    def test_known_overview_then_adopted(self):
        response = self._post(PERIODS, _period(overview_item_id="LOCAL:lusophone-music"))

        assert response.status_code == status.HTTP_201_CREATED, response.content

    def test_adopted_addition_delete_rename_or_non_overview_then_refused(self):
        # Manual overviews are refused by the API, so the stored row is seeded like an imported one.
        addition = CurationEntry.objects.create(
            list_name="genre_additions",
            key="LOCAL:lusophone-test-music",
            values={
                "label": "Lusophone test music",
                "is_overview": True,
                "decision_id": "lusophone-test",
                "decision_source": "testing",
            },
            reason="r",
        )
        response = self._post(PERIODS, _period(overview_item_id="LOCAL:lusophone-test-music"))
        assert response.status_code == status.HTTP_201_CREATED, response.content
        url = reverse("curation-entry", kwargs={"list_name": "genre_additions", "uuid": addition.uuid})
        # Once imported, the addition's own node must not count as another declaration.
        flags = patch(
            "grow.genre_graph.service.reference_overview_flags",
            return_value={"LOCAL:lusophone-test-music": True},
        )
        flags.start()
        self.addCleanup(flags.stop)

        self._assert_refused(self.api_client.delete(path=url), "adopts the overview")
        for change in ({"item_id": "LOCAL:other-test-music"}, {"is_overview": False}):
            response = self.api_client.patch(path=url, data={"row": change}, format="json")
            self._assert_refused(response, "adopts the overview")

    def test_associated_period_delete_then_refused(self):
        period = self._post(PERIODS, _period())
        place = self._post(PLACES, _place())
        url = self._url(PERIODS, period)

        self._assert_refused(self.api_client.delete(path=url), "unknown periods")
        assert self.api_client.delete(path=self._url(PLACES, place)).status_code == status.HTTP_204_NO_CONTENT
        assert self.api_client.delete(path=url).status_code == status.HTTP_204_NO_CONTENT

    def test_associated_period_rename_then_refused(self):
        period = self._post(PERIODS, _period())
        self._post(PLACES, _place())

        response = self.api_client.patch(
            path=self._url(PERIODS, period), data={"row": {"period_id": "identity:franco@other"}}, format="json"
        )

        self._assert_refused(response, "unknown periods")

    def test_stored_invalid_registry_then_export_409(self):
        CurationEntry.objects.create(list_name=PLACES, key=f"{FRANCO}\t{COUNTRY}", values={}, reason="r")

        assert self.api_client.get(path=EXPORT).status_code == status.HTTP_409_CONFLICT


class TestIdentityLanguageWrites(IdentityTestCase):
    def test_create_then_exported(self):
        assert self.api_client.get(path=EXPORT).json()[LANGUAGES] == []
        assert self._post(PERIODS, _period()).status_code == status.HTTP_201_CREATED
        assert self._post(LANGUAGES, _language()).status_code == status.HTTP_201_CREATED
        assert self._post(LANGUAGES, _language("ara")).status_code == status.HTTP_201_CREATED
        export = self.api_client.get(path=EXPORT).json()
        assert export[LANGUAGES] == [_language("ara"), _language()]
        assert export[PLACES] == []

    def test_invalid_language_rows_then_refused(self):
        self._assert_refused(self._post(LANGUAGES, _language()), "unknown periods")
        self._post(PERIODS, _period())
        for code, error in (
            ("Wol", "Must be a lowercase ISO 639-3 code (wol)"),
            ("wo", "Must be a lowercase ISO 639-3 code (wol)"),
            ("fre", "Unknown ISO 639-3 code fre"),
            ("mis", "Unknown ISO 639-3 code mis"),
        ):
            with self.subTest(code=code):
                response = self._post(LANGUAGES, _language(code))
                self._assert_refused(response, error)
                self._assert_refused(response, "'language_code'")
        response = self._post(LANGUAGES, {**_language(), "reason": " "})
        self._assert_refused(response, "Required")
        self._assert_refused(response, "'reason'")
        assert self._post(LANGUAGES, _language()).status_code == status.HTTP_201_CREATED
        assert self._post(LANGUAGES, _language()).status_code == status.HTTP_400_BAD_REQUEST

    def test_referenced_period_cannot_be_renamed_or_deleted(self):
        period = self._post(PERIODS, _period())
        language = self._post(LANGUAGES, _language())
        url = self._url(PERIODS, period)
        renamed = self.api_client.patch(path=url, data={"row": {"period_id": "identity:franco@other"}}, format="json")
        self._assert_refused(renamed, "unknown periods")
        self._assert_refused(self.api_client.delete(path=url), "unknown periods")
        assert self.api_client.delete(path=self._url(LANGUAGES, language)).status_code == status.HTTP_204_NO_CONTENT
        assert self.api_client.delete(path=url).status_code == status.HTTP_204_NO_CONTENT

    def test_stored_invalid_language_then_export_409(self):
        assert self._post(PERIODS, _period()).status_code == status.HTTP_201_CREATED
        for period_id, code in (("identity:unknown@main", "fra"), (FRANCO, "fre")):
            with self.subTest(period_id=period_id, code=code):
                stored = CurationEntry.objects.create(
                    list_name=LANGUAGES, key=f"{period_id}\t{code}", values={}, reason="testing"
                )
                assert self.api_client.get(path=EXPORT).status_code == status.HTTP_409_CONFLICT
                stored.delete()


class TestIdentityRegistryRemaps(IdentityTestCase):
    def _report(self, remaps: list[dict]):
        pipeline = APIClient()
        pipeline.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)
        return pipeline.post(
            path=reverse("curation-wikidata-resolutions"), data={"remaps": remaps, "review": []}, format="json"
        )

    def test_remap_of_adopted_addition_and_its_period_then_both_applied(self):
        values = {"item_id": "Q999999900", "label": "music of X", "is_overview": True}
        addition = CurationEntry.objects.create(
            list_name="genre_additions",
            key="Q999999900",
            values={**values, "decision_id": "d", "decision_source": "testing"},
            reason="r",
        )
        period = {k: v for k, v in _period(overview_item_id="Q999999900").items() if k not in ("period_id", "reason")}
        CurationEntry.objects.create(list_name=PERIODS, key=FRANCO, values=period, reason="r")
        change = {"from": "Q999999900", "to": "Q999999901"}

        response = self._report(
            [
                {"list": "genre_additions", "key": "Q999999900", "column": "item_id", **change},
                {"list": PERIODS, "key": FRANCO, "column": "overview_item_id", **change},
            ]
        )

        assert response.json() == {"remappedCount": 2, "reviewCount": 0}, response.content
        addition.refresh_from_db()
        assert addition.key == "Q999999901"

    def test_remap_making_two_periods_adopt_one_overview_then_review(self):
        for period_id, overview in ((FRANCO, "Q999999901"), ("identity:luso@main", "Q999999900")):
            values = {k: v for k, v in _period(overview_item_id=overview).items() if k not in ("period_id", "reason")}
            CurationEntry.objects.create(list_name=PERIODS, key=period_id, values=values, reason="r")
        remap = {
            "list": PERIODS,
            "key": "identity:luso@main",
            "column": "overview_item_id",
            "from": "Q999999900",
            "to": "Q999999901",
        }

        response = self._report([remap])

        assert response.json() == {"remappedCount": 0, "reviewCount": 1}, response.content
        assert self.api_client.get(path=EXPORT).status_code == status.HTTP_200_OK


class TestIdentityPlaceWithoutRegionMap(TestCase):
    def test_no_region_map_then_refused(self):
        CurationEntry.objects.create(
            list_name=PERIODS,
            key=FRANCO,
            values={k: v for k, v in _period().items() if k not in ("period_id", "reason")},
            reason="r",
        )

        response = self.api_client.post(
            path=reverse("curation-entries", kwargs={"list_name": PLACES}), data={"row": _place()}, format="json"
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "No region map imported yet" in str(response.json())
