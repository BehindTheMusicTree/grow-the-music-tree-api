import importlib
import json

from django.apps import apps
from django.conf import settings
from django.urls import reverse
from rest_framework import status
from the_music_tree_grow_contracts.curation_lists import CURATION_LISTS

from grow.authentication.Principal import Principal
from grow.curation.history import FORMER_LIST_NAMES
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.WikidataItem import WikidataItem
from grow.model.history.HistoryEntry import HistoryEntry
from tests.utils.AppTestCase import AppTestCase

ITEM = {"item_id": "Q999999991", "reason": "testing"}
OTHER = {"item_id": "Q999999992", "reason": "testing"}

backfill = importlib.import_module("grow.migrations.0037_curation_history_list_name").add_list_name


class TestCurationHistory(AppTestCase):
    def _history(self, **params) -> list[dict]:
        response = self.api_client.get(path=reverse("curation-history"), data=params)
        assert response.status_code == status.HTTP_200_OK
        return response.json()["results"]

    def _create(self, row: dict, list_name: str = "theme_genres") -> str:
        response = self.api_client.post(
            path=reverse("curation-entries", kwargs={"list_name": list_name}), data={"row": row}
        )
        assert response.status_code == status.HTTP_201_CREATED
        return response.json()["uuid"]

    def test_edits_then_newest_first_with_list_name_snapshots(self):
        uuid = self._create(ITEM)
        url = reverse("curation-entry", kwargs={"list_name": "theme_genres", "uuid": uuid})
        self.api_client.patch(path=url, data={"row": {"reason": "changed"}}, format="json")
        self.api_client.delete(path=url)

        history = self._history(entry=uuid)

        assert [h["action"] for h in history] == ["deleted", "updated", "created"]
        assert {h["entry"] for h in history} == {uuid}
        assert json.loads(history[1]["newValue"]) == {"list_name": "theme_genres", **ITEM, "reason": "changed"}
        assert history[0]["actorPseudo"] is not None

    def test_filter_by_list_and_item(self):
        theme = self._create(ITEM)
        self._create(OTHER, "indigenous_to_exclusions")

        assert [h["entry"] for h in self._history(list="theme_genres")] == [theme]
        assert [h["entry"] for h in self._history(item_id="Q999999991")] == [theme]
        assert self._history(item_id="Q99999999") == []

    def test_retired_expression_styles_history_then_found_by_item(self):
        entry = self._create(ITEM)
        snapshot = {"list_name": "expression_styles", "expression_item_id": ITEM["item_id"], "style_item_id": "Q5"}
        HistoryEntry.objects.filter(content_uuid=entry).update(new_value=json.dumps(snapshot))

        [change] = self._history(item_id="Q5")
        assert change["entry"] == entry
        assert json.loads(change["newValue"]) == snapshot

    def test_filter_by_renamed_list_then_former_name_edits_included(self):
        old = self._create(ITEM)
        new = self._create(OTHER)
        for uuid, list_name, row in ((old, "canonical_roots", ITEM), (new, "global_roots", OTHER)):
            HistoryEntry.objects.filter(content_uuid=uuid).update(new_value=json.dumps({"list_name": list_name, **row}))

        assert {h["entry"] for h in self._history(list="global_roots")} == {old, new}
        response = self.api_client.get(path=reverse("curation-history"), data={"list": "canonical_roots"})
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_former_names_then_none_is_a_current_list_and_each_key_is(self):
        assert set(FORMER_LIST_NAMES) <= set(CURATION_LISTS)
        former_names = [name for names in FORMER_LIST_NAMES.values() for name in names]
        assert not set(former_names) & set(CURATION_LISTS)
        assert len(former_names) == len(set(former_names))

    def test_filter_by_current_list_then_every_former_name_matched(self):
        entry = self._create(ITEM)
        for list_name, former_names in FORMER_LIST_NAMES.items():
            for former_name in former_names:
                snapshot = json.dumps({"list_name": former_name, **ITEM})
                HistoryEntry.objects.filter(content_uuid=entry).update(old_value=snapshot, new_value=None)

                assert [h["entry"] for h in self._history(list=list_name)] == [entry], former_name

    def test_former_item_columns_then_filtered_by_item_and_labelled(self):
        entry = self._create(ITEM)
        WikidataItem.objects.create(item_id="Q5", label="Parent")
        for column in ("parent_item_id", "parent_id", "child_item_id", "origin_item_id"):
            HistoryEntry.objects.filter(content_uuid=entry).update(new_value=json.dumps({column: "Q5"}))

            response = self.api_client.get(path=reverse("curation-history"), data={"item_id": "Q5"})

            assert [h["entry"] for h in response.json()["results"]] == [entry], column
            assert response.json()["labels"]["Q5"] == "Parent", column

    def test_curator_key_edit_then_history_actor_is_curation_bot_pseudo(self):
        self.api_client.credentials(HTTP_X_API_KEY=settings.CURATION_API_KEY)
        self._create(ITEM)
        self.api_client.credentials()
        self.api_client.force_authenticate(
            user=self.admin, token=Principal(role="admin", email=self.admin.email, sub=settings.ADMIN_GOOGLE_SUB)
        )

        [entry] = self._history()

        assert entry["actorPseudo"] == "curation-bot"

    def test_pipeline_edit_then_null_actor(self):
        CurationEntry.objects.upsert("theme_genres", ITEM)

        [entry] = self._history()

        assert entry["actorPseudo"] is None

    def test_invalid_filters_then_400(self):
        for params in ({"list": "nope"}, {"entry": "nope"}, {"item_id": "nope"}):
            response = self.api_client.get(path=reverse("curation-history"), data=params)
            assert response.status_code == status.HTTP_400_BAD_REQUEST, params

    def test_backfill_then_list_name_added_to_live_entries_only(self):
        uuid = self._create(ITEM)
        HistoryEntry.objects.filter(content_uuid=uuid).update(new_value=json.dumps(ITEM))

        backfill(apps, None)

        assert json.loads(HistoryEntry.objects.get(content_uuid=uuid).new_value)["list_name"] == "theme_genres"
