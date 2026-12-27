import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from django.conf import settings
from django.db import OperationalError, connection, transaction
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.curation.SourceDifference import SourceDifference
from grow.model.curation.SourceDifferenceReport import SourceDifferenceReport
from grow.model.import_run.ImportRun import ImportRun
from grow.view.source_difference import AppPagination
from tests.integration.permission.test_google_id_token_auth import VERIFY, VIEWER_CLAIMS
from tests.utils.AppTestCase import AppTestCase


def _difference(**values) -> dict:
    return {
        "objectId": "Q5777",
        "objectLabel": "Extremadura",
        "objectKind": "subdivision",
        "field": "end_year",
        "source": "wikidata",
        "sourceValue": None,
        "suggestedValue": None,
        "referenceValue": "1983",
        "valueLabel": None,
        **values,
    }


class TestSourceDifferences(AppTestCase):
    def setUp(self):
        super().setUp()
        self.pipeline = APIClient()
        self.pipeline.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)
        self.url = reverse("curation-source-differences")

    def _report(self, *differences: dict, object_type: str = "place"):
        return self.pipeline.post(
            self.url, {"objectType": object_type, "differences": list(differences)}, format="json"
        )

    def _read(self, **params) -> dict:
        response = self.api_client.get(path=self.url, data={"object_type": "place", **params})
        assert response.status_code == status.HTTP_200_OK, response.content
        return response.json()

    def test_nothing_received(self):
        body = self._read()

        assert body["report"] is None
        assert body["results"] == []

    def test_reported_values_are_read_back_with_nulls(self):
        response = self._report(_difference())

        assert response.status_code == status.HTTP_200_OK, response.content
        assert response.json() == {"objectType": "place", "count": 1}
        body = self._read()
        assert body["results"] == [_difference()]
        assert body["report"]["count"] == 1
        assert body["report"]["reportedOn"]

    def test_a_report_replaces_the_previous_one(self):
        self._report(_difference(), _difference(objectId="Q10"))

        self._report(_difference(objectId="Q11"))

        assert [r["objectId"] for r in self._read()["results"]] == ["Q11"]

    def test_an_empty_report_differs_from_no_report(self):
        self._report(_difference())

        self._report()

        body = self._read()
        assert body["results"] == []
        assert body["report"]["count"] == 0

    def test_an_invalid_document_changes_nothing(self):
        self._report(_difference())
        for differences in ([_difference(field="colour")], [_difference(), _difference(referenceValue="1900")]):
            response = self._report(*differences)

            assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content

        assert self._report(object_type="genre").status_code == status.HTTP_400_BAD_REQUEST
        assert self.pipeline.post(self.url, [], format="json").status_code == status.HTTP_400_BAD_REQUEST
        assert list(SourceDifference.objects.values_list("reference_value", flat=True)) == ["1983"]

    def test_an_unstorable_string_is_refused_and_a_long_value_kept(self):
        self._report(_difference())
        for value in ("a\x00b", "\ud800"):
            # `json.dumps` escapes the surrogate, which the test client's renderer cannot encode.
            document = {"objectType": "place", "differences": [_difference(sourceValue=value)]}
            response = self.pipeline.post(self.url, json.dumps(document), content_type="application/json")

            assert response.status_code == status.HTTP_400_BAD_REQUEST, response.content
        assert self._read()["report"]["count"] == 1

        # Incompressible and longer than a B-tree entry can be.
        long_value = secrets.token_hex(8000)
        assert self._report(_difference(sourceValue=long_value)).status_code == status.HTTP_200_OK
        assert self._read()["results"][0]["sourceValue"] == long_value

    def test_filters_and_pagination(self):
        self._report(
            _difference(),
            _difference(field="label", sourceValue="a", suggestedValue="a"),
            _difference(objectId="Q10", field="existence", source="curation", suggestedValue="present"),
        )

        body = self._read(field="end_year")
        assert (body["overallTotal"], body["report"]["count"]) == (1, 3)
        assert [r["field"] for r in self._read(source="curation")["results"]] == ["existence"]
        assert self._read(source="unknown")["results"] == []
        page = self._read(page=2, page_size=2)
        assert (len(page["results"]), page["totalPages"]) == (1, 2)

    def test_invalid_query(self):
        self._report(_difference())
        invalid = (
            {},
            {"object_type": "genre"},
            {"object_type": "place", "field": "colour"},
            {"object_type": "place", "source": "a\x00b"},
        )
        for params in invalid:
            response = self.api_client.get(path=self.url, data=params)

            assert response.status_code == status.HTTP_400_BAD_REQUEST, params

    def test_auth(self):
        document = {"objectType": "place", "differences": []}
        query = {"object_type": "place"}
        assert APIClient().post(self.url, document, format="json").status_code == 401
        assert APIClient().get(self.url, query).status_code == 401
        assert self.pipeline.get(self.url, query).status_code == 403
        self.api_client.credentials(HTTP_AUTHORIZATION="Bearer some-token")
        with patch(VERIFY, return_value=VIEWER_CLAIMS):
            assert self.api_client.post(path=self.url, data=document).status_code == 403
            assert self.api_client.get(path=self.url, data=query).status_code == 403

    def test_a_report_touches_no_review_item_nor_import_run(self):
        self._report(_difference())

        assert not CurationReviewItem.objects.exists()
        assert not ImportRun.objects.exists()


def _lock_report_from_another_connection() -> None:
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '200ms'")
            SourceDifferenceReport.objects.select_for_update().get(pk="place")
    finally:
        connection.close()


@pytest.mark.django_db(transaction=True)
def test_a_report_cannot_replace_the_one_being_read():
    pipeline = APIClient()
    pipeline.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)
    url = reverse("curation-source-differences")
    pipeline.post(url, {"objectType": "place", "differences": [_difference()]}, format="json")
    paginate = AppPagination.paginate_queryset

    def paginate_while_another_report_arrives(*args, **kwargs):
        with ThreadPoolExecutor(1) as executor, pytest.raises(OperationalError, match="lock timeout"):
            executor.submit(_lock_report_from_another_connection).result()
        return paginate(*args, **kwargs)

    admin = APIClient()
    with (
        patch.object(AppPagination, "paginate_queryset", paginate_while_another_report_arrives),
        patch("grow.view.permission.IsAdmin.IsAdmin.has_permission", return_value=True),
    ):
        response = admin.get(url, {"object_type": "place"})

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["report"]["count"] == 1
