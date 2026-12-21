import gzip
import hashlib
import importlib
import json
from types import SimpleNamespace

import pytest
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.urls import reverse
from rest_framework import status

from tests.utils.AppTestCase import AppTestCase

migration = importlib.import_module("grow.migrations.0221_place_anchorings_from_regional")
repair = importlib.import_module("grow.migrations.0222_repair_place_anchoring_decisions")
PREVIOUS = "0220_place_anchor_choices"
COPIED = "0221_place_anchorings_from_regional"
ITEM = "Q9794"
OVERVIEW = "Q572717"
PLACE = "Q766"
REPAIRED = f"grow-914:{ITEM}:{OVERVIEW}:{PLACE}"
SEP = migration.KEY_SEPARATOR
PROVENANCE = {"decision_id": "d1", "decision_source": "gold"}


class TestRepairPlaceAnchoringDecisions(AppTestCase):
    def setUp(self):
        super().setUp()
        loader = MigrationLoader(connection)
        self.apps = loader.project_state(("grow", PREVIOUS)).apps
        self.apps_copied = loader.project_state(("grow", COPIED)).apps
        self.entries = self.apps.get_model("grow", "CurationEntry").objects
        self.editor = SimpleNamespace(connection=connection)

    def _snapshot(self, regions: list[dict]) -> None:
        body = json.dumps({"regions": regions}).encode()
        checksum = hashlib.sha256(body).hexdigest()
        RegionMapFile = self.apps.get_model("grow", "RegionMapFile")
        Snapshot = self.apps.get_model("grow", "RegionMapSnapshot")
        RegionMapFile.objects.create(sha256=checksum, body=gzip.compress(body), size=len(body))
        Snapshot.objects.create(checksum=checksum)

    def _regional(self, item: str, overview: str):
        return self.entries.create(
            list_name=migration.SOURCE_LIST, key=f"{item}{SEP}{overview}", values=PROVENANCE, reason="kept"
        )

    def _decision(self, list_name: str, key: str) -> str:
        return self.entries.get(list_name=list_name, key=key).values["decision_id"]

    def _copied_pair(self) -> None:
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW}])
        self._regional(ITEM, OVERVIEW)
        migration.forwards(self.apps, None)


class TestRepairAfterCopy(TestRepairPlaceAnchoringDecisions):
    def test_export_returns_409_after_0221_then_200_after_the_repair(self):
        self._copied_pair()
        conflict = self.api_client.get(path=reverse("curation-export"))
        assert conflict.status_code == status.HTTP_409_CONFLICT
        assert [v["kind"] for v in conflict.json()["violations"]] == ["duplicate_decision"]

        repair.forwards(self.apps_copied, self.editor)
        repaired = self._decision(migration.TARGET_LIST, f"{ITEM}{SEP}{PLACE}")

        assert self.api_client.get(path=reverse("curation-export")).status_code == status.HTTP_200_OK
        assert repaired == REPAIRED
        assert self._decision(migration.SOURCE_LIST, f"{ITEM}{SEP}{OVERVIEW}") == "d1"
        assert self.entries.get(list_name=migration.TARGET_LIST).reason == "kept"

    def test_a_same_item_copy_with_another_reason_stops_without_changes(self):
        self._copied_pair()
        self.entries.filter(list_name=migration.TARGET_LIST).update(reason="edited")

        with pytest.raises(RuntimeError, match="not a copy 0221 made"):
            repair.forwards(self.apps_copied, self.editor)

        assert self._decision(migration.TARGET_LIST, f"{ITEM}{SEP}{PLACE}") == "d1"
        assert self._decision(migration.SOURCE_LIST, f"{ITEM}{SEP}{OVERVIEW}") == "d1"

    def test_repeating_the_repair_changes_nothing(self):
        self._copied_pair()
        repair.forwards(self.apps_copied, self.editor)
        first = self._decision(migration.TARGET_LIST, f"{ITEM}{SEP}{PLACE}")

        repair.forwards(self.apps_copied, self.editor)

        assert self._decision(migration.TARGET_LIST, f"{ITEM}{SEP}{PLACE}") == first

    def test_no_shared_decision_needs_no_repair(self):
        self._regional(ITEM, OVERVIEW)

        repair.forwards(self.apps_copied, self.editor)

        assert self._decision(migration.SOURCE_LIST, f"{ITEM}{SEP}{OVERVIEW}") == "d1"
        assert not self.entries.filter(list_name=migration.TARGET_LIST).exists()

    def test_a_repaired_id_already_in_use_stops_without_changes(self):
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW}])
        self._regional(ITEM, OVERVIEW)
        self.entries.create(
            list_name=migration.TARGET_LIST, key=f"{ITEM}{SEP}{PLACE}", values=PROVENANCE, reason="kept"
        )
        self.entries.create(
            list_name="genre_additions",
            key=f"Q1{SEP}Q2",
            values={"decision_id": REPAIRED},
            reason="x",
        )

        with pytest.raises(RuntimeError, match="already in use"):
            repair.forwards(self.apps_copied, self.editor)

        assert self._decision(migration.TARGET_LIST, f"{ITEM}{SEP}{PLACE}") == "d1"

    def test_a_shared_decision_that_is_not_a_copy_stops_without_changes(self):
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW}])
        self._regional(ITEM, OVERVIEW)
        self.entries.create(list_name=migration.TARGET_LIST, key=f"Q1{SEP}{PLACE}", values=PROVENANCE, reason="kept")

        with pytest.raises(RuntimeError, match="not a copy 0221 made"):
            repair.forwards(self.apps_copied, self.editor)

        assert self._decision(migration.TARGET_LIST, f"Q1{SEP}{PLACE}") == "d1"
        assert self._decision(migration.SOURCE_LIST, f"{ITEM}{SEP}{OVERVIEW}") == "d1"


class TestRepairReversal(TestRepairPlaceAnchoringDecisions):
    def test_backwards_restores_the_copied_decision_so_0221_reverses(self):
        self._copied_pair()
        repair.forwards(self.apps_copied, self.editor)

        repair.backwards(self.apps_copied, self.editor)

        assert self._decision(migration.TARGET_LIST, f"{ITEM}{SEP}{PLACE}") == "d1"
        migration.backwards(self.apps, self.editor)
        assert not self.entries.filter(list_name=migration.TARGET_LIST).exists()

    def test_backwards_refuses_when_the_regional_copy_changed_without_changes(self):
        self._copied_pair()
        repair.forwards(self.apps_copied, self.editor)
        self.entries.filter(list_name=migration.SOURCE_LIST).update(reason="edited")

        with pytest.raises(RuntimeError, match="no longer matches its regional copy"):
            repair.backwards(self.apps_copied, self.editor)

        assert self._decision(migration.TARGET_LIST, f"{ITEM}{SEP}{PLACE}") == REPAIRED

    def test_repair_and_reversal_ignore_a_region_map_removed_after_0221(self):
        self._copied_pair()
        self.apps.get_model("grow", "RegionMapSnapshot").objects.all().delete()

        repair.forwards(self.apps_copied, self.editor)
        assert self._decision(migration.TARGET_LIST, f"{ITEM}{SEP}{PLACE}") == REPAIRED

        repair.backwards(self.apps_copied, self.editor)
        assert self._decision(migration.TARGET_LIST, f"{ITEM}{SEP}{PLACE}") == "d1"

    def test_backwards_refuses_a_second_place_claiming_the_same_regional_copy(self):
        self._copied_pair()
        repair.forwards(self.apps_copied, self.editor)
        self.entries.create(
            list_name=migration.TARGET_LIST,
            key=f"{ITEM}{SEP}Q2",
            values={"decision_id": f"grow-914:{ITEM}:{OVERVIEW}:Q2", "decision_source": "gold"},
            reason="kept",
        )

        with pytest.raises(RuntimeError, match="nothing was changed"):
            repair.backwards(self.apps_copied, self.editor)

        assert self._decision(migration.TARGET_LIST, f"{ITEM}{SEP}{PLACE}") == REPAIRED
        assert self._decision(migration.TARGET_LIST, f"{ITEM}{SEP}Q2") == f"grow-914:{ITEM}:{OVERVIEW}:Q2"

    def test_backwards_refuses_an_edited_repaired_decision_without_changes(self):
        self._copied_pair()
        repair.forwards(self.apps_copied, self.editor)
        self.entries.filter(list_name=migration.TARGET_LIST).update(
            values={"decision_id": "grow-914:hand-edited", "decision_source": "gold"}
        )

        with pytest.raises(RuntimeError, match="nothing was changed"):
            repair.backwards(self.apps_copied, self.editor)

        assert self._decision(migration.TARGET_LIST, f"{ITEM}{SEP}{PLACE}") == "grow-914:hand-edited"
