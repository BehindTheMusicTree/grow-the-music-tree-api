from django.urls import reverse
from rest_framework import status
from the_music_tree_grow_contracts.curation_lists import CURATION_LISTS

from tests.utils.AppTestCase import AppTestCase

NAME = "region_parent_overrides"
ADD = {"child_id": "Q1", "parent_id": "Q2", "action": "add", "reason": "Attested"}


class TestRegionParentOverrides(AppTestCase):
    def _create(self, row: dict):
        return self.api_client.post(path=reverse("curation-entries", kwargs={"list_name": NAME}), data={"row": row})

    def _export(self) -> list:
        return self.api_client.get(path=reverse("curation-export")).json()[NAME]

    def test_list_is_registered_with_a_pair_key_and_no_dates(self):
        spec = CURATION_LISTS[NAME]
        assert spec.key == ("child_id", "parent_id")
        assert spec.columns == ("child_id", "parent_id", "action", "reason")

    def test_empty_list_is_exported_then_add_and_remove_round_trip(self):
        assert self._export() == []
        remove = {**ADD, "parent_id": "Q3", "action": "remove"}
        for row in (ADD, remove):
            assert self._create(row).status_code == status.HTTP_201_CREATED
        assert self._export() == [ADD, remove]

    def test_period_id_is_accepted(self):
        row = {**ADD, "child_id": "Q1@1713"}
        assert self._create(row).status_code == status.HTTP_201_CREATED
        assert self._export() == [row]

    def test_invalid_ids_are_rejected_without_writing(self):
        for column in ("child_id", "parent_id"):
            for invalid in ("Q1@0", "LOCAL:region", "region", "Q2\n"):
                with self.subTest(column=column, invalid=invalid):
                    response = self._create({**ADD, column: invalid})
                    assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert self._export() == []

    def test_invalid_rows_are_rejected_without_writing(self):
        without_action = {column: value for column, value in ADD.items() if column != "action"}
        for row in (
            without_action,
            {**ADD, "action": "replace"},
            {**ADD, "parent_id": "Q1"},
            {**ADD, "start_year": "1700"},
        ):
            with self.subTest(row=row):
                assert self._create(row).status_code == status.HTTP_400_BAD_REQUEST
        assert self._export() == []

    def test_same_child_and_parent_twice_is_rejected(self):
        assert self._create(ADD).status_code == status.HTTP_201_CREATED
        assert self._create({**ADD, "action": "remove"}).status_code == status.HTTP_400_BAD_REQUEST

    def test_update_and_delete_follow_the_entry_url(self):
        response = self._create(ADD)
        assert response.status_code == status.HTTP_201_CREATED
        entry_url = reverse("curation-entry", kwargs={"list_name": NAME, "uuid": response.json()["uuid"]})
        updated = {**ADD, "action": "remove"}
        patched = self.api_client.patch(path=entry_url, data={"row": updated}, format="json")
        assert patched.status_code == status.HTTP_200_OK
        assert self._export() == [updated]
        assert self.api_client.delete(path=entry_url).status_code == status.HTTP_204_NO_CONTENT
        assert self._export() == []
