import gzip
import hashlib
import importlib
import json
from types import SimpleNamespace

import pytest
from django.db import OperationalError, connection, transaction
from django.db.migrations.loader import MigrationLoader

from grow.curation.rows import WRITE_LOCK_ID
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from tests.integration.curation.test_place_anchorings import _held_write_lock
from tests.utils.AppTestCase import AppTestCase

migration = importlib.import_module("grow.migrations.0221_place_anchorings_from_regional")
PREVIOUS = "0220_place_anchor_choices"
OVERVIEW = "LOCAL:region-ov"
PLACE = "Q142"
PROVENANCE = {"decision_id": "d1", "decision_source": "gold"}


class TestCase(AppTestCase):
    def setUp(self):
        super().setUp()
        self.apps = MigrationLoader(connection).project_state(("grow", PREVIOUS)).apps
        self.entries = self.apps.get_model("grow", "CurationEntry").objects
        self.rules = self.apps.get_model("grow", "GenreEdgeRule").objects
        self.editor = SimpleNamespace(connection=connection)

    def _snapshot(self, regions: list[dict]) -> None:
        body = json.dumps({"regions": regions}).encode()
        checksum = hashlib.sha256(body).hexdigest()
        RegionMapFile = self.apps.get_model("grow", "RegionMapFile")
        Snapshot = self.apps.get_model("grow", "RegionMapSnapshot")
        RegionMapFile.objects.create(sha256=checksum, body=gzip.compress(body), size=len(body))
        Snapshot.objects.create(checksum=checksum)

    def _regional(self, item: str, overview: str, reason: str = "kept"):
        return self.entries.create(
            list_name=migration.SOURCE_LIST,
            key=f"{item}{migration.KEY_SEPARATOR}{overview}",
            values=PROVENANCE,
            reason=reason,
        )

    def _prohibits(self, item: str, overview: str) -> bool:
        return self.rules.filter(
            relation="classification", item_id=item, target_item_id=overview, action="prohibit"
        ).exists()


class TestPlaceAnchoringsFromRegional(TestCase):
    def test_forwards_turns_the_anchoring_into_a_place_and_prohibits_the_overview_edge(self):
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW}])
        self._regional("Q1", OVERVIEW)

        migration.forwards(self.apps, None)

        migrated = self.entries.get(list_name=migration.TARGET_LIST, key=f"Q1{migration.KEY_SEPARATOR}{PLACE}")
        assert migrated.values == PROVENANCE
        assert migrated.reason == "kept"
        assert self._prohibits("Q1", OVERVIEW)
        assert self.rules.get(item_id="Q1", target_item_id=OVERVIEW).decision_id == f"grow-910:Q1:{OVERVIEW}"
        assert self.entries.filter(list_name=migration.SOURCE_LIST).exists()

    def test_backwards_removes_the_migrated_rows_and_keeps_the_frozen_ones(self):
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW}])
        self._regional("Q1", OVERVIEW)
        migration.forwards(self.apps, None)

        migration.backwards(self.apps, self.editor)

        assert not self.entries.filter(list_name=migration.TARGET_LIST).exists()
        assert not self.rules.filter(decision_id__startswith=migration.DECISION_PREFIX).exists()
        assert self.entries.filter(list_name=migration.SOURCE_LIST).exists()

    def test_backwards_refuses_without_deleting_when_a_curator_added_a_place_anchor(self):
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW}])
        self._regional("Q1", OVERVIEW)
        migration.forwards(self.apps, None)
        self.entries.create(list_name=migration.TARGET_LIST, key="Q2\tQ9", values=PROVENANCE, reason="added")

        with pytest.raises(RuntimeError, match="nothing was removed"):
            migration.backwards(self.apps, self.editor)

        assert self.entries.filter(list_name=migration.TARGET_LIST).count() == 2
        assert self._prohibits("Q1", OVERVIEW)

    def test_no_regional_rows_needs_no_snapshot(self):
        migration.forwards(self.apps, None)

        assert not self.entries.filter(list_name=migration.TARGET_LIST).exists()

    def test_overview_without_a_place_stops_the_migration(self):
        self._snapshot([{"id": PLACE, "overviewItemId": "LOCAL:other"}])
        self._regional("Q1", OVERVIEW)

        with pytest.raises(RuntimeError, match="has no place in the region map"):
            migration.forwards(self.apps, None)

    def test_overview_with_several_places_stops_the_migration(self):
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW}, {"id": "Q143", "overviewItemId": OVERVIEW}])
        self._regional("Q1", OVERVIEW)

        with pytest.raises(RuntimeError, match="has several places"):
            migration.forwards(self.apps, None)

    def test_asserted_classification_stops_the_migration(self):
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW}])
        self._regional("Q1", OVERVIEW)
        self.rules.create(relation="classification", item_id="Q1", target_item_id=OVERVIEW, action="assert")

        with pytest.raises(RuntimeError, match="already asserts"):
            migration.forwards(self.apps, None)

    def test_existing_prohibition_is_kept_without_a_duplicate(self):
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW}])
        self._regional("Q1", OVERVIEW)
        self.rules.create(relation="classification", item_id="Q1", target_item_id=OVERVIEW, action="prohibit")

        migration.forwards(self.apps, None)

        assert self.entries.filter(list_name=migration.TARGET_LIST).count() == 1
        assert self.rules.filter(item_id="Q1", target_item_id=OVERVIEW).count() == 1

    def test_backwards_keeps_a_prohibition_that_predates_0221(self):
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW}])
        self._regional("Q1", OVERVIEW)
        self.rules.create(relation="classification", item_id="Q1", target_item_id=OVERVIEW, action="prohibit")
        migration.forwards(self.apps, None)

        migration.backwards(self.apps, self.editor)

        assert not self.entries.filter(list_name=migration.TARGET_LIST).exists()
        assert not self.rules.get(item_id="Q1", target_item_id=OVERVIEW).decision_id.startswith(
            migration.DECISION_PREFIX
        )

    def test_backwards_refuses_when_a_prohibition_that_predates_0221_was_deleted(self):
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW}])
        self._regional("Q1", OVERVIEW)
        self.rules.create(relation="classification", item_id="Q1", target_item_id=OVERVIEW, action="prohibit")
        migration.forwards(self.apps, None)
        self.rules.filter(item_id="Q1", target_item_id=OVERVIEW).delete()

        with pytest.raises(RuntimeError, match="nothing was removed"):
            migration.backwards(self.apps, self.editor)

        assert self.entries.filter(list_name=migration.TARGET_LIST).count() == 1

    def test_backwards_keeps_a_prohibition_that_predates_0221_and_a_curator_rewrote(self):
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW, "note": "rewritten prohibit"}])
        self._regional("Q1", OVERVIEW)
        rule = self.rules.create(
            relation="classification", item_id="Q1", target_item_id=OVERVIEW, action="prohibit", decision_id="curator-0"
        )
        migration.forwards(self.apps, None)
        before = json.dumps({"decision_id": rule.decision_id, "reason": rule.reason})
        self.rules.filter(pk=rule.pk).update(decision_id="curator-1", reason="curator decision")
        HistoryEntry.objects.record(
            GenreEdgeRule.objects.get(pk=rule.pk), action=HistoryAction.UPDATED, actor=None, old_value=before
        )

        migration.backwards(self.apps, self.editor)

        assert not self.entries.filter(list_name=migration.TARGET_LIST).exists()
        assert self.rules.filter(decision_id="curator-1", action="prohibit").exists()


class TestPlaceAnchoringsReversal(TestCase):
    """Each field the reversal relies on: a change to any of them refuses it, and nothing is removed."""

    def setUp(self):
        super().setUp()
        self._snapshot([{"id": PLACE, "overviewItemId": OVERVIEW}])
        self._regional("Q1", OVERVIEW)
        migration.forwards(self.apps, None)

    def _refused(self) -> None:
        with pytest.raises(RuntimeError, match="nothing was removed"):
            migration.backwards(self.apps, self.editor)
        assert self.entries.filter(list_name=migration.TARGET_LIST).count() == 1
        assert self.rules.filter(decision_id__startswith=migration.DECISION_PREFIX).count() == 1

    def test_refuses_an_edited_place_anchoring_reason(self):
        self.entries.filter(list_name=migration.TARGET_LIST).update(reason="edited")
        self._refused()

    def test_refuses_an_edited_place_anchoring_decision_source(self):
        self.entries.filter(list_name=migration.TARGET_LIST).update(values={**PROVENANCE, "decision_source": "curator"})
        self._refused()

    def test_refuses_a_moved_place_anchoring(self):
        self.entries.filter(list_name=migration.TARGET_LIST).update(key=f"Q1{migration.KEY_SEPARATOR}Q9")
        self._refused()

    def test_refuses_an_edited_prohibition_action(self):
        self.rules.filter(decision_id__startswith=migration.DECISION_PREFIX).update(action="assert")
        self._refused()

    def test_refuses_an_edited_prohibition_target(self):
        self.rules.filter(decision_id__startswith=migration.DECISION_PREFIX).update(target_item_id="LOCAL:other")
        self._refused()

    def test_refuses_an_edited_prohibition_reason(self):
        self.rules.filter(decision_id__startswith=migration.DECISION_PREFIX).update(reason="edited")
        self._refused()

    def test_refuses_a_deleted_prohibition(self):
        self.rules.filter(decision_id__startswith=migration.DECISION_PREFIX).delete()

        with pytest.raises(RuntimeError, match="is gone since 0221: nothing was removed"):
            migration.backwards(self.apps, self.editor)

        assert self.entries.filter(list_name=migration.TARGET_LIST).count() == 1

    def test_refuses_a_renamed_prohibition(self):
        self.rules.filter(decision_id__startswith=migration.DECISION_PREFIX).update(decision_id="curator-1")

        with pytest.raises(RuntimeError, match="renamed to curator-1: nothing was removed"):
            migration.backwards(self.apps, self.editor)

        assert self.entries.filter(list_name=migration.TARGET_LIST).count() == 1
        assert self.rules.filter(decision_id="curator-1").exists()

    def test_refuses_a_prohibition_a_curator_rewrote_as_their_own(self):
        # Written as the curation write path does: the history keeps the state before the edit.
        rule = self.rules.get(decision_id__startswith=migration.DECISION_PREFIX)
        before = json.dumps({"decision_id": rule.decision_id, "reason": rule.reason})
        self.rules.filter(pk=rule.pk).update(decision_id="curator-1", reason="curator decision")
        HistoryEntry.objects.record(
            GenreEdgeRule.objects.get(pk=rule.pk), action=HistoryAction.UPDATED, actor=None, old_value=before
        )

        with pytest.raises(RuntimeError, match="rewritten since as curator-1: nothing was removed"):
            migration.backwards(self.apps, self.editor)

        assert self.entries.filter(list_name=migration.TARGET_LIST).count() == 1
        assert self.rules.filter(decision_id="curator-1", action="prohibit").exists()

    def test_reversal_waits_for_the_curation_write_lock(self):
        # Another session holds the lock: the reversal's own wait is bounded here, and it deletes nothing.
        connection.cursor().execute("SELECT set_config('lock_timeout', '200ms', true)")
        with _held_write_lock(), pytest.raises(OperationalError), transaction.atomic():
            migration.backwards(self.apps, self.editor)

        assert self.entries.filter(list_name=migration.TARGET_LIST).exists()
        assert self._prohibits("Q1", OVERVIEW)

    def test_reversal_locks_the_key_the_curation_writes_use(self):
        assert migration.WRITE_LOCK_ID == WRITE_LOCK_ID
