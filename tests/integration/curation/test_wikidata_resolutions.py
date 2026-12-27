from unittest.mock import patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from tests.integration.permission.test_google_id_token_auth import VERIFY, VIEWER_CLAIMS
from tests.utils.AppTestCase import AppTestCase

OLD, NEW = "Q999999900", "Q999999901"


def _remap(list_name: str, key: str, column: str = "item_id", old: str = OLD, new: str = NEW) -> dict:
    return {"list": list_name, "key": key, "column": column, "from": old, "to": new}


def _entry(list_name: str, key: str, **values) -> CurationEntry:
    return CurationEntry.objects.create(list_name=list_name, key=key, values=values, reason="r")


class TestWikidataResolutions(AppTestCase):
    def setUp(self):
        super().setUp()
        self.pipeline = APIClient()
        self.pipeline.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)

    def _report(self, remaps: list[dict], review: list[dict] | None = None):
        return self.pipeline.post(
            path=reverse("curation-wikidata-resolutions"),
            data={"remaps": remaps, "review": review or []},
            format="json",
        )

    def _review(self) -> list[dict]:
        response = self.api_client.get(path=reverse("curation-review"))
        assert response.status_code == status.HTTP_200_OK
        return response.json()

    def test_remap_key_then_rewritten_with_pipeline_history(self):
        entry = _entry("technique_genres", OLD)

        response = self._report([_remap("technique_genres", OLD)])

        assert response.status_code == status.HTTP_200_OK, response.content
        assert response.json() == {"remappedCount": 1, "reviewCount": 0}
        entry.refresh_from_db()
        assert entry.key == NEW
        [history] = HistoryEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(CurationEntry), action=HistoryAction.UPDATED
        )
        assert history.content_uuid == entry.uuid
        assert history.actor is None
        assert OLD in history.old_value and NEW in history.new_value

    def test_remap_stored_overview_then_rewritten(self):
        entry = _entry(
            "genre_additions",
            OLD,
            item_id=OLD,
            is_overview=True,
            label="music of X",
            decision_id="d",
            decision_source="gold",
        )

        response = self._report([_remap("genre_additions", OLD)])

        assert response.json() == {"remappedCount": 1, "reviewCount": 0}, response.content
        entry.refresh_from_db()
        assert entry.key == NEW

    def test_remap_value_and_composite_key_then_rewritten(self):
        main = GenreEdgeRule.objects.create(
            relation="classification", item_id="Q999999001", target_item_id=OLD, action="assert"
        )
        edge = GenreEdgeRule.objects.create(
            relation="influence", item_id="Q999999002", target_item_id="Q999999003", action="assert"
        )

        response = self._report(
            [
                {"rule_id": str(main.uuid), "column": "target_item_id", "from": OLD, "to": NEW},
                {"rule_id": str(edge.uuid), "column": "item_id", "from": "Q999999002", "to": "Q999999020"},
                {"rule_id": str(edge.uuid), "column": "target_item_id", "from": "Q999999003", "to": "Q999999030"},
            ]
        )

        assert response.json()["remappedCount"] == 3
        main.refresh_from_db()
        edge.refresh_from_db()
        assert main.target_item_id == NEW
        assert (edge.item_id, edge.target_item_id) == ("Q999999020", "Q999999030")

    def test_remap_by_rule_id_then_rewritten(self):
        rule = GenreEdgeRule.objects.create(
            relation="classification", item_id="Q999999001", target_item_id=OLD, action="assert"
        )

        response = self._report([{"rule_id": str(rule.uuid), "column": "target_item_id", "from": OLD, "to": NEW}])

        assert response.json() == {"remappedCount": 1, "reviewCount": 0}
        rule.refresh_from_db()
        assert rule.target_item_id == NEW

    def test_remap_by_rule_id_clashing_then_review_item_with_rule(self):
        rule = GenreEdgeRule.objects.create(
            relation="classification", item_id="Q999999001", target_item_id=OLD, action="assert"
        )
        GenreEdgeRule.objects.create(
            relation="classification", item_id="Q999999001", target_item_id=NEW, action="prohibit"
        )

        response = self._report([{"rule_id": str(rule.uuid), "column": "target_item_id", "from": OLD, "to": NEW}])

        assert response.json() == {"remappedCount": 0, "reviewCount": 1}
        [item] = self._review()
        assert (item["ruleId"], item["reason"], item["target"]) == (rule.decision_id, "redirect_conflict", NEW)

    def _stored_overview_parent(self, item_id: str, target_item_id: str) -> GenreEdgeRule:
        # `bulk_create` skips the manager, which refuses new genre -> overview asserts (#622).
        GenreEdgeRule.objects.bulk_create(
            [GenreEdgeRule(relation="classification", item_id=item_id, target_item_id=target_item_id, action="assert")]
        )
        return GenreEdgeRule.objects.get(item_id=item_id, target_item_id=target_item_id)

    def _overview(self, item_id: str) -> None:
        _entry(
            "regional_overview_types",
            item_id,
            decision_id=f"o-{item_id}",
            decision_source="gold",
            overview_type="current",
        )

    def test_remap_overview_under_overview_then_rewritten(self):
        for item_id in ("Q999999040", OLD, NEW):
            self._overview(item_id)
        rule = self._stored_overview_parent("Q999999040", OLD)

        response = self._report([{"rule_id": str(rule.uuid), "column": "target_item_id", "from": OLD, "to": NEW}])

        assert response.json() == {"remappedCount": 1, "reviewCount": 0}, response.content
        rule.refresh_from_db()
        assert rule.target_item_id == NEW

    def test_remap_nested_overview_onto_an_unknown_id_then_rewritten(self):
        for item_id in ("Q999999040", OLD):
            self._overview(item_id)
        rule = self._stored_overview_parent(OLD, "Q999999040")

        response = self._report([{"rule_id": str(rule.uuid), "column": "item_id", "from": OLD, "to": NEW}])

        assert response.json() == {"remappedCount": 1, "reviewCount": 0}, response.content
        rule.refresh_from_db()
        assert rule.item_id == NEW

    def test_remap_genre_parent_onto_overview_then_review_item(self):
        self._overview(NEW)
        rule = self._stored_overview_parent("Q999999040", OLD)

        response = self._report([{"rule_id": str(rule.uuid), "column": "target_item_id", "from": OLD, "to": NEW}])

        assert response.json() == {"remappedCount": 0, "reviewCount": 1}, response.content
        rule.refresh_from_db()
        assert rule.target_item_id == OLD
        [item] = self._review()
        assert (item["reason"], item["target"]) == ("redirect_conflict", NEW)

    def test_remap_onto_the_rules_other_end_then_self_edge_review_item(self):
        for column, other_column in (("item_id", "target_item_id"), ("target_item_id", "item_id")):
            with self.subTest(column=column):
                ends = {column: OLD, other_column: NEW}
                rule = GenreEdgeRule.objects.create(relation="classification", action="assert", **ends)

                response = self._report([{"rule_id": rule.decision_id, "column": column, "from": OLD, "to": NEW}])

                assert response.json() == {"remappedCount": 0, "reviewCount": 1}
                [item] = self._review()
                assert (item["ruleId"], item["reason"], item["target"]) == (rule.decision_id, "redirect_self_edge", NEW)
                rule.delete()

    def test_rule_id_with_list_or_wrong_column_then_400(self):
        rule_id = "00000000-0000-0000-0000-000000000001"

        for item in (
            {"rule_id": rule_id, "list": "genre_edges", "key": "Q1", "column": "item_id"},
            {"rule_id": rule_id, "column": "overview_item_id"},
        ):
            response = self._report([{**item, "from": OLD, "to": NEW}])
            assert response.status_code == status.HTTP_400_BAD_REQUEST, item

    def test_remap_onto_existing_or_exclusive_entry_then_review_item(self):
        _entry("technique_genres", OLD)
        _entry("technique_genres", NEW)
        _entry("theme_genres", "Q999999005")
        _entry("out_of_scope_genres", "Q999999006")

        response = self._report(
            [_remap("technique_genres", OLD), _remap("theme_genres", "Q999999005", old="Q999999005", new="Q999999006")]
        )

        assert response.json() == {"remappedCount": 0, "reviewCount": 2}
        assert CurationEntry.objects.filter(key=OLD).exists()
        assert [(i["key"], i["itemId"], i["reason"], i["target"]) for i in self._review()] == [
            (OLD, OLD, "redirect_conflict", NEW),
            ("Q999999005", "Q999999005", "redirect_conflict", "Q999999006"),
        ]
        assert all(i["evidence"] is None for i in self._review())

    def test_unknown_entry_or_already_fixed_then_skipped(self):
        _entry("technique_genres", "Q999999007")

        response = self._report(
            [_remap("technique_genres", OLD), _remap("technique_genres", "Q999999007", old="Q999999008")]
        )

        assert response.json() == {"remappedCount": 0, "reviewCount": 0}
        assert not HistoryEntry.objects.filter(action=HistoryAction.UPDATED).exists()

    def test_report_then_replaces_previous_review_items(self):
        missing = {
            "list": "theme_genres",
            "key": "Q999999009",
            "column": "item_id",
            "itemId": "Q999999009",
            "reason": "missing",
        }
        self._report([], [missing])
        self._report([], [{**missing, "key": "Q999999010", "itemId": "Q999999010", "reason": "not_in_tree"}])

        [item] = self._review()
        assert item["key"] == "Q999999010"
        assert item["reason"] == "not_in_tree"
        assert item["target"] is None
        assert "reportedOn" in item

    def test_report_then_keeps_graph_alerts_listed_without_rule(self):
        reasons = [
            CurationReviewItem.Reason.GENRE_NOT_IN_GRAPH,
            CurationReviewItem.Reason.UNEXPECTED_ROOT,
            CurationReviewItem.Reason.MISSING_ROOT,
        ]
        for reason in reasons:
            CurationReviewItem.objects.create(column="item_id", item_id=f"LOCAL:{reason}", reason=reason)

        self._report([], [])

        items = {item["reason"]: item for item in self._review()}
        assert items.keys() == set(reasons)
        for reason, item in items.items():
            assert item["key"] is None and item["list"] is None and item["itemId"] == f"LOCAL:{reason}"

    def test_rule_review_reasons_then_stored(self):
        for reason in ("invalid_rule", "unreached_genre"):
            item = {"list": "theme_genres", "key": OLD, "column": "item_id", "itemId": OLD, "reason": reason}
            assert self._report([], [item]).status_code == status.HTTP_200_OK
            [stored] = self._review()
            assert stored["reason"] == reason
        item["evidence"] = {"detail": "parent is regional, expected global"}
        assert self._report([], [item]).status_code == status.HTTP_200_OK
        assert self._review()[0]["evidence"] == {"detail": "parent is regional, expected global"}

    def test_unreached_genre_then_stored_with_detail(self):
        rule = GenreEdgeRule.objects.create(
            relation="classification", item_id="Q999999901", target_item_id="Q999999902", action="assert"
        )
        item = {
            "rule_id": str(rule.uuid),
            "column": "item_id",
            "itemId": "Q999999901",
            "reason": "unreached_genre",
            "evidence": {"detail": "reaches no overview nor global root"},
        }

        response = self._report([], [item])

        assert response.status_code == status.HTTP_200_OK, response.content
        stored = CurationReviewItem.objects.get(reason="unreached_genre")
        assert stored.rule_id == rule.pk
        [shown] = self._review()
        assert shown["reason"] == "unreached_genre"
        assert shown["evidence"] == {"detail": "reaches no overview nor global root"}

    def test_review_evidence_then_round_trips(self):
        evidence = {
            "label": "Foo rock",
            "modified": "2026-10-01T12:00:00Z",
            "instanceOf": [{"id": "Q5", "label": "human"}, {"id": "Q999999011", "label": None}],
            "subclassOf": [],
            "hasIndigenousTo": False,
            "conflictList": "theme_genres",
        }
        item = {"list": "theme_genres", "key": OLD, "column": "item_id", "itemId": OLD, "reason": "not_in_tree"}

        response = self._report([], [{**item, "evidence": evidence}, {**item, "key": NEW, "evidence": None}])

        assert response.status_code == status.HTTP_200_OK, response.content
        assert [i["evidence"] for i in self._review()] == [{**evidence, "modified": "2026-10-01T12:00:00+00:00"}, None]

    def test_invalid_evidence_then_400(self):
        item = {"list": "theme_genres", "key": OLD, "column": "item_id", "itemId": OLD, "reason": "not_in_tree"}
        for evidence in [
            {"comment": "x"},
            {"instanceOf": [{"id": "Q5", "label": "human", "extra": 1}]},
            {"instanceOf": [{"id": "bad", "label": None}]},
            {"conflictList": "nope"},
        ]:
            assert self._report([], [{**item, "evidence": evidence}]).status_code == status.HTTP_400_BAD_REQUEST
        assert CurationReviewItem.objects.count() == 0

    def test_invalid_report_then_400(self):
        for remap in [
            _remap("nope", OLD),
            _remap("technique_genres", OLD, new="bad"),
            _remap("technique_genres", OLD, column="parent_item_id"),
        ]:
            assert self._report([remap]).status_code == status.HTTP_400_BAD_REQUEST
        assert CurationReviewItem.objects.count() == 0

    def test_auth(self):
        url = reverse("curation-wikidata-resolutions")
        assert APIClient().post(url, {"remaps": [], "review": []}, format="json").status_code == 401
        assert self.pipeline.get(reverse("curation-review")).status_code == status.HTTP_403_FORBIDDEN
        self.api_client.credentials(HTTP_AUTHORIZATION="Bearer some-token")
        with patch(VERIFY, return_value=VIEWER_CLAIMS):
            assert self.api_client.post(path=url, data={"remaps": [], "review": []}).status_code == 403
            assert self.api_client.get(path=reverse("curation-review")).status_code == 403


class TestSyntheticOverviewReviewItemsSurvive(AppTestCase):
    def setUp(self):
        super().setUp()
        self.pipeline = APIClient()
        self.pipeline.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)

    def _report(self, remaps):
        return self.pipeline.post(
            path=reverse("curation-wikidata-resolutions"), data={"remaps": remaps, "review": []}, format="json"
        )

    def test_wikidata_report_keeps_synthetic_overview_items(self):
        CurationReviewItem.objects.create(
            column="item_id",
            item_id="LOCAL:region-q1",
            reason=CurationReviewItem.Reason.SYNTHETIC_OVERVIEW_ORPHANED,
        )
        CurationReviewItem.objects.create(
            list_name="duplicate_genres", key=OLD, column="item_id", item_id=OLD, reason="missing"
        )

        assert self._report([]).status_code == status.HTTP_200_OK

        assert list(CurationReviewItem.objects.values_list("item_id", flat=True)) == ["LOCAL:region-q1"]

    def test_review_endpoint_lists_synthetic_overview_items_without_list_or_key(self):
        CurationReviewItem.objects.create(
            column="item_id",
            item_id="LOCAL:region-q1",
            reason=CurationReviewItem.Reason.SYNTHETIC_OVERVIEW_RENAMED,
        )
        response = self.api_client.get(path=reverse("curation-review"))

        assert response.status_code == status.HTTP_200_OK, response.content
        assert [(i["list"], i["key"], i["itemId"], i["target"]) for i in response.json()] == [
            (None, None, "LOCAL:region-q1", None)
        ]

    def test_pipeline_cannot_report_synthetic_overview_reasons(self):
        item = {"list": "duplicate_genres", "key": OLD, "column": "item_id", "item_id": OLD}
        response = self.pipeline.post(
            path=reverse("curation-wikidata-resolutions"),
            data={"remaps": [], "review": [{**item, "reason": "synthetic_overview_orphaned"}]},
            format="json",
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
