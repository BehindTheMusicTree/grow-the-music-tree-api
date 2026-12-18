from django.urls import reverse
from rest_framework import status
from the_music_tree_grow_contracts.curation_lists import CURATION_LISTS

from tests.utils.AppTestCase import AppTestCase

NAME = "region_parent_overrides"
UNBOUNDED = {"child_id": "Q1", "parent_id": "Q2", "start_year": "", "end_year": ""}


class TestRegionParentOverrides(AppTestCase):
    def _create(self, row: dict):
        return self.api_client.post(path=reverse("curation-entries", kwargs={"list_name": NAME}), data={"row": row})

    def _export(self) -> dict:
        return self.api_client.get(path=reverse("curation-export")).json()[NAME]

    def test_list_is_registered_with_a_pair_key_and_dated_bounds(self):
        spec = CURATION_LISTS[NAME]
        assert spec.key == ("child_id", "parent_id")
        assert spec.columns == ("child_id", "parent_id", "start_year", "end_year")
        assert not spec.has_reason

    def test_empty_list_is_exported_then_unbounded_row_round_trips(self):
        assert self._export() == []
        row = {"child_id": "Q4", "parent_id": "Q5", "start_year": None, "end_year": ""}
        assert self._create(row).status_code == status.HTTP_201_CREATED
        assert self._export() == [{"child_id": "Q4", "parent_id": "Q5", "start_year": "", "end_year": ""}]

    def test_transfer_keeps_two_rows_for_one_child_with_a_shared_transition_year(self):
        before = {**UNBOUNDED, "end_year": "1713"}
        after = {**UNBOUNDED, "parent_id": "Q3", "start_year": "1713"}
        assert self._create(before).status_code == status.HTTP_201_CREATED
        assert self._create(after).status_code == status.HTTP_201_CREATED
        assert self._export() == [before, after]

    def test_same_child_and_parent_twice_is_rejected(self):
        assert self._create(UNBOUNDED).status_code == status.HTTP_201_CREATED
        assert self._create({**UNBOUNDED, "end_year": "1800"}).status_code == status.HTTP_400_BAD_REQUEST

    def test_invalid_qids_are_rejected_without_writing(self):
        for column in ("child_id", "parent_id"):
            for invalid in ("Q0", "Q1@1713", "LOCAL:region", "region", "Q2\n"):
                with self.subTest(column=column, invalid=invalid):
                    response = self._create({**UNBOUNDED, column: invalid})
                    assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert self._export() == []

    def test_invalid_years_are_rejected_without_writing(self):
        for start, end in (("1.5", ""), ("x", ""), ("", "1.5"), ("1800", "1700"), ("1800", "1800")):
            with self.subTest(start=start, end=end):
                response = self._create({**UNBOUNDED, "start_year": start, "end_year": end})
                assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert self._export() == []

    def test_open_side_bounds_and_integer_years_are_accepted(self):
        only_start = {**UNBOUNDED, "start_year": "1700"}
        only_end = {**UNBOUNDED, "child_id": "Q3", "end_year": "1700"}
        negative = {**UNBOUNDED, "child_id": "Q6", "start_year": "-500", "end_year": "0"}
        for row in (only_start, only_end, negative):
            assert self._create(row).status_code == status.HTTP_201_CREATED
        assert self._export() == [only_start, only_end, negative]

    def test_update_and_delete_follow_the_entry_url(self):
        row = {**UNBOUNDED, "end_year": "1713"}
        response = self._create(row)
        assert response.status_code == status.HTTP_201_CREATED
        entry_url = reverse("curation-entry", kwargs={"list_name": NAME, "uuid": response.json()["uuid"]})
        patched = self.api_client.patch(path=entry_url, data={"row": {**row, "end_year": "1714"}}, format="json")
        assert patched.status_code == status.HTTP_200_OK
        assert self._export() == [{**row, "end_year": "1714"}]
        assert self.api_client.delete(path=entry_url).status_code == status.HTTP_204_NO_CONTENT
        assert self._export() == []
