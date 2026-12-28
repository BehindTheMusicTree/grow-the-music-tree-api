import pytest
from django.urls import reverse
from rest_framework import status
from the_music_tree_genre_graph import GraphValidationError
from the_music_tree_genre_kit.genre_graph.models import GenreGraphDataset
from the_music_tree_genre_kit.genre_graph.storage import replace_graph

from grow.curation.rows import InvalidRow, RowConflict, check_edit, find_graph_removal_error
from grow.curation.rule_set import find_rule_set_violations, known_global_genres, known_kinds
from grow.genre_graph.service import DATASET_KEY, reference_overview_flags
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from tests.utils.AppTestCase import AppTestCase
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.openapi import assert_response_matches_schema

A, B = "Q999991001", "Q999991002"


def _exclude(list_name: str, item_id: str) -> None:
    CurationEntry.objects.create(list_name=list_name, key=item_id, values={}, reason="r")


def _root(item_id: str) -> None:
    _graph("global_roots", item_id, f"root-{item_id}")


def _edge(relation: str, item_id: str, target_item_id: str, action: str = "assert") -> None:
    GenreEdgeRule.objects.bulk_create(
        [GenreEdgeRule(relation=relation, item_id=item_id, target_item_id=target_item_id, action=action)]
    )


def _violations() -> list:
    return find_rule_set_violations(CurationEntry.objects.filter(), GenreEdgeRule.objects.filter())


DANCE, DANCE_POP = "Q999993001", "Q999993002"
LOCAL_DANCE = "LOCAL:old-dance"
MBID = "11111111-1111-4111-8111-111111111111"
PROVENANCE = {"decision_id": "d1", "decision_source": "admin curation", "reason": "r"}
MERGE_ROW = {"source_item_id": DANCE, "target_item_id": DANCE_POP, "operation": "replace", **PROVENANCE}
REFERENCING_ROWS = {
    "genre_precedence": {"item_id": DANCE_POP, "over_item_id": DANCE, "reason": "r"},
    "genre_disambiguation": {"musicbrainz_genre_name": "club", "item_id": DANCE, "is_default": "", "reason": "r"},
    "genre_disambiguation_context": {
        "musicbrainz_genre_name": "club",
        "item_id": DANCE_POP,
        "context_item_id": DANCE,
        "reason": "r",
    },
    "song_genre": {"musicbrainz_recording_id": MBID, "genre_item_id": DANCE, **PROVENANCE},
    "umbrella_stylistic_genres": {"item_id": DANCE, "reason": "r"},
    "essential_songs": {"item_id": DANCE, "musicbrainz_recording_id": MBID, "position": "1", "reason": "r"},
    "summary_overrides": {"item_id": DANCE, "summary": "s", "reason": "r"},
    "global_genre_scene": {"item_id": DANCE, "scene": "commercial", "reason": "r"},
    "global_genre_pop_side": {"root_item_id": DANCE, "pop_child_item_id": DANCE_POP, "reason": "r"},
    "global_roots": {"item_id": DANCE, **PROVENANCE},
    "overview_reclassifications": {"item_id": DANCE, "reason": "r"},
    "genre_merges": MERGE_ROW,
    "genre_additions": {"item_id": LOCAL_DANCE, "is_overview": "false", "label": "Old dance", **PROVENANCE},
}
PRUNING_LIST_NAMES = ("umbrella_non_stylistic_genres", "theme_genres")


def _referenced_item(list_name: str) -> str:
    return LOCAL_DANCE if list_name == "genre_additions" else DANCE


class TestExcludedReferences(AppTestCase):
    def _assert_refused(self, stored: str, row: dict, refused: str, refused_row: dict, match: str) -> None:
        CurationEntry.objects.all().delete()
        CurationEntry.objects.upsert(stored, row)
        with pytest.raises(InvalidRow, match=match):
            CurationEntry.objects.upsert(refused, refused_row)
        with pytest.raises(RowConflict, match=match):
            check_edit(CurationEntry.objects.filter(), refused, refused_row)

    def test_excluding_a_referenced_genre_is_refused(self):
        for pruning_list in PRUNING_LIST_NAMES:
            for list_name, row in REFERENCING_ROWS.items():
                with self.subTest(pruning_list=pruning_list, list_name=list_name):
                    item = _referenced_item(list_name)
                    match = f"{item} is in {pruning_list} but {list_name}"
                    exclusion = {"item_id": item, "reason": "r"}
                    self._assert_refused(list_name, row, pruning_list, exclusion, match)

    def test_referencing_an_excluded_genre_is_refused(self):
        for pruning_list in PRUNING_LIST_NAMES:
            for list_name, row in REFERENCING_ROWS.items():
                with self.subTest(pruning_list=pruning_list, list_name=list_name):
                    item = _referenced_item(list_name)
                    match = f"{item} is in {pruning_list} but {list_name}"
                    exclusion = {"item_id": item, "reason": "r"}
                    self._assert_refused(pruning_list, exclusion, list_name, row, match)

    def test_excluding_the_second_item_of_a_row_is_refused_in_both_orders(self):
        exclusion = {"item_id": DANCE_POP, "reason": "r"}
        for list_name in ("genre_disambiguation_context", "global_genre_pop_side", "genre_merges"):
            with self.subTest(list_name=list_name):
                match = f"{DANCE_POP} is in theme_genres but {list_name}"
                row = REFERENCING_ROWS[list_name]
                self._assert_refused(list_name, row, "theme_genres", exclusion, match)
                self._assert_refused("theme_genres", exclusion, list_name, row, match)

    def test_excluding_a_stored_replacement_overview_item_is_refused(self):
        _store_replacement()

        with pytest.raises(InvalidRow, match=f"{DANCE} is in theme_genres but synthetic_overview_resolutions"):
            CurationEntry.objects.upsert("theme_genres", {"item_id": DANCE, "reason": "r"})

    def test_stored_replacement_overview_item_is_a_violation(self):
        _exclude("theme_genres", DANCE)
        _store_replacement()

        [violation] = [v for v in _violations() if v.kind == "excluded_reference"]

        assert violation.items == {DANCE}

    def test_removed_overview_without_replacement_is_accepted(self):
        _exclude("theme_genres", DANCE)
        row = {"item_id": "LOCAL:region-x", "action": "remove", "replacement_item_id": "", "reason": "r"}

        assert CurationEntry.objects.upsert("synthetic_overview_resolutions", row) == "created"

    def test_alias_and_label_override_on_an_excluded_genre_are_accepted(self):
        _exclude("theme_genres", DANCE)
        CurationEntry.objects.create(
            list_name="genre_alias",
            key="club",
            values={"target_item_id": DANCE, "wikidata_genre_name": "club"},
            reason="r",
        )
        CurationEntry.objects.create(list_name="label_overrides", key=DANCE, values={"display_label": "x"}, reason="r")

        assert [v for v in _violations() if v.kind == "excluded_reference"] == []

    def test_stored_reference_is_a_violation(self):
        _exclude("umbrella_non_stylistic_genres", DANCE)
        CurationEntry.objects.create(list_name="genre_precedence", key=f"{DANCE_POP}\t{DANCE}", values={}, reason="r")

        [violation] = _violations()

        assert violation.kind == "excluded_reference"
        assert DANCE in violation.items


def _store_replacement() -> None:
    """A `replace` row predates its freeze: it can be stored but no longer written."""
    CurationEntry.objects.create(
        list_name="synthetic_overview_resolutions",
        key="LOCAL:region-x",
        values={"action": "replace", "replacement_item_id": DANCE},
        reason="r",
    )


class TestLocationAliasViolations(AppTestCase):
    def test_manager_upsert_prevents_chains_and_export_rejects_stored_chains(self):
        name = "location_aliases"
        CurationEntry.objects.upsert(name, {"alias_qid": A, "canonical_qid": B, "reason": "Same place"})
        c = "Q999991003"
        with pytest.raises(InvalidRow, match=f"Location alias targets must not themselves be aliases: {B}"):
            CurationEntry.objects.upsert(name, {"alias_qid": B, "canonical_qid": c, "reason": "Same place"})

        CurationEntry.objects.bulk_create(
            [CurationEntry(list_name=name, key=B, values={"canonical_qid": c}, reason="Same place")]
        )
        [violation] = _violations()
        assert violation.kind == name
        assert violation.items == {A, B}
        response = self.api_client.get(path=reverse("curation-export"))
        assert response.status_code == status.HTTP_409_CONFLICT
        assert violation.message in str(response.json())

    def test_export_rejects_malformed_stored_location_alias_rows(self):
        for values, reason, error in (
            ({"canonical_qid": B}, "", "Required"),
            ({"canonical_qid": B, "alias_qid": "Q42"}, "Same place", "expected only canonical_qid"),
        ):
            with self.subTest(values=values, reason=reason):
                CurationEntry.objects.filter(list_name="location_aliases").delete()
                CurationEntry.objects.bulk_create(
                    [CurationEntry(list_name="location_aliases", key=A, values=values, reason=reason)]
                )
                response = self.api_client.get(path=reverse("curation-export"))
                assert response.status_code == status.HTTP_409_CONFLICT
                assert error in str(response.json())


class TestRootRegionalConflict(AppTestCase):
    def test_regional_rule_on_a_root_then_invalid_row(self):
        _root(A)

        with self.assertRaises(InvalidRow) as raised:
            GenreEdgeRule.objects.upsert("classification", A, B, action="assert", reason="r")

        assert "accepted global root" in raised.exception.errors["item_id"]

    def test_root_on_a_regional_item_then_invalid_row(self):
        GenreEdgeRule.objects.upsert("classification", A, B, action="assert", reason="r")

        with self.assertRaises(RowConflict):
            check_edit(
                CurationEntry.objects.filter(),
                "global_roots",
                {"item_id": A, "decision_id": "d", "decision_source": "gold", "reason": "r"},
            )

    def test_stored_conflict_then_found_and_export_409(self):
        _root(A)
        _edge("classification", A, B)

        assert [v.kind for v in _violations()] == ["root_parent"]
        response = self.api_client.get(path=reverse("curation-export"))
        assert response.status_code == status.HTTP_409_CONFLICT
        assert assert_response_matches_schema(response, reverse("curation-export"))["violations"][0]["item_ids"] == [A]

    def test_valid_state_then_no_violation_and_export_200(self):
        assert _violations() == []
        assert self.api_client.get(path=reverse("curation-export")).status_code == status.HTTP_200_OK


class TestExcludedEdgeConflict(AppTestCase):
    def test_edge_on_an_excluded_item_then_invalid_row(self):
        for pruning_list in PRUNING_LIST_NAMES:
            for item_id, target_item_id in ((A, B), (B, A)):
                with self.subTest(pruning_list=pruning_list, item_id=item_id):
                    CurationEntry.objects.all().delete()
                    _exclude(pruning_list, A)

                    with self.assertRaises(InvalidRow) as raised:
                        GenreEdgeRule.objects.upsert(
                            "classification", item_id, target_item_id, action="assert", reason="r"
                        )

                    assert pruning_list in str(raised.exception.errors)

    def test_prohibit_edge_on_an_excluded_item_then_created(self):
        _exclude("umbrella_non_stylistic_genres", A)

        assert GenreEdgeRule.objects.upsert("classification", A, B, action="prohibit", reason="r") == "created"

    def test_excluding_an_item_with_an_edge_then_row_conflict(self):
        GenreEdgeRule.objects.upsert("classification", A, B, action="assert", reason="r")

        for pruning_list in PRUNING_LIST_NAMES:
            with self.subTest(pruning_list=pruning_list), self.assertRaises(RowConflict):
                check_edit(CurationEntry.objects.filter(), pruning_list, {"item_id": A, "reason": "r"})

    def test_unrelated_stored_violation_then_edit_still_allowed(self):
        for pruning_list in PRUNING_LIST_NAMES:
            with self.subTest(pruning_list=pruning_list):
                CurationEntry.objects.all().delete()
                GenreEdgeRule.objects.all().delete()
                _exclude(pruning_list, A)
                _edge("classification", A, B)

                assert [v.kind for v in _violations()] == ["excluded_edge"]
                result = GenreEdgeRule.objects.upsert("classification", "Q999991003", B, action="assert", reason="r")
                assert result == "created"

    def test_item_in_two_exclusive_lists_then_exclusivity_violation(self):
        _exclude("theme_genres", A)
        _exclude("technique_genres", A)

        assert "exclusivity" in {v.kind for v in _violations()}


class TestStoredViolationsDontBlockOthers(AppTestCase):
    def test_rule_under_a_conflicted_root_then_created(self):
        _root(A)
        _edge("classification", A, B)

        assert GenreEdgeRule.objects.upsert("classification", "Q999991003", A, action="assert") == "created"

    def test_remove_rule_on_an_excluded_item_then_allowed(self):
        _exclude("theme_genres", A)

        GenreEdgeRule.objects.upsert("classification", A, B, action="prohibit", reason="r")

        assert _violations() == []


def _graph(list_name: str, key: str, decision: str, **values: str | bool) -> None:
    CurationEntry.objects.create(
        list_name=list_name,
        key=key,
        values={**values, "decision_id": decision, "decision_source": "gold"},
        reason="r",
    )


def _local(item: str, kind: str, decision: str) -> None:
    _graph("genre_additions", item, decision, is_overview=kind == "overview", label=item)
    if kind == "genre":
        _root(item)


def _kinds() -> list[str]:
    return sorted(v.kind for v in _violations())


class TestGraphViolations(AppTestCase):
    def test_reused_decision_then_duplicate_decision_and_export_409(self):
        _graph("global_roots", "Q1", "d1")
        _graph("global_roots", "Q2", "d1")

        assert _kinds() == ["duplicate_decision"]
        assert self.api_client.get(path=reverse("curation-export")).status_code == status.HTTP_409_CONFLICT

    def test_undeclared_local_then_violation(self):
        _graph("regional_anchorings", "Q1\tLOCAL:ghost", "d1")

        assert _kinds() == ["undeclared_local"]

    def test_merge_from_generated_identity_node_then_accepted(self):
        _local("LOCAL:over-a", "overview", "d1")
        _graph("genre_merges", "LOCAL:identity-franco-main\tLOCAL:over-a", "d2", operation="merge")

        assert _kinds() == []

    def test_wrong_local_kind_then_violation(self):
        _local("LOCAL:genre-a", "genre", "d1")
        _graph("regional_anchorings", "Q1\tLOCAL:genre-a", "d2")

        assert _kinds() == ["local_kind"]

    def test_overview_classified_under_local_genre_then_violation(self):
        _local("LOCAL:genre-a", "genre", "d1")
        _local("LOCAL:over-a", "overview", "d2")
        _edge("classification", "LOCAL:over-a", "LOCAL:genre-a")

        assert _kinds() == ["local_kind"]

    def test_overview_as_derivation_end_then_violation(self):
        _local("LOCAL:over-a", "overview", "d1")
        _edge("derivation", "Q1", "LOCAL:over-a")

        assert _kinds() == ["local_kind"]

    def test_overview_as_influence_end_then_violation(self):
        _local("LOCAL:over-a", "overview", "d1")
        _edge("influence", "LOCAL:over-a", "Q1", "prohibit")

        assert _kinds() == ["local_kind"]

    def test_genre_derivation_then_no_violation(self):
        _local("LOCAL:genre-a", "genre", "d1")
        _edge("derivation", "LOCAL:genre-a", "Q1")

        assert _kinds() == []

    def test_classification_cycle_then_violation(self):
        _local("LOCAL:a", "overview", "d1")
        _local("LOCAL:b", "overview", "d2")
        _edge("classification", "LOCAL:a", "LOCAL:b")
        _edge("classification", "LOCAL:b", "LOCAL:a")

        assert _kinds() == ["classification_cycle"]

    def test_prohibited_classification_cycle_then_no_violation(self):
        _local("LOCAL:a", "overview", "d1")
        _local("LOCAL:b", "overview", "d2")
        _edge("classification", "LOCAL:a", "LOCAL:b")
        _edge("classification", "LOCAL:b", "LOCAL:a", "prohibit")

        assert _violations() == []

    def test_second_global_parent_then_violation(self):
        ModelFixtureFactory(None).create_genre("P1", wikidata_id="Q999991010")
        ModelFixtureFactory(None).create_genre("P2", wikidata_id="Q999991011")
        _local("LOCAL:x", "genre", "d1")
        _edge("classification", "LOCAL:x", "Q999991010")
        _edge("classification", "LOCAL:x", "Q999991011")

        assert "second_global_parent" in _kinds()

    def test_consistent_graph_then_export_200(self):
        _local("LOCAL:a", "overview", "d1")
        _graph("regional_anchorings", "Q1\tLOCAL:a", "d2")

        assert _violations() == []
        assert self.api_client.get(path=reverse("curation-export")).status_code == status.HTTP_200_OK


class TestMergeLocals(AppTestCase):
    def test_merge_naming_undeclared_local_then_violation(self):
        _graph("genre_merges", "LOCAL:x\tQ1", "d1", operation="merge")

        assert _kinds() == ["undeclared_local"]

    def test_merge_local_declared_by_addition_list_then_no_violation(self):
        CurationEntry.objects.create(
            list_name="genre_additions",
            key="LOCAL:x",
            values={
                "item_id": "LOCAL:x",
                "is_overview": False,
                "label": "x",
                "decision_id": "add-x",
                "decision_source": "gold",
                "reason": "r",
            },
            reason="r",
        )
        _root("LOCAL:x")
        _graph("genre_merges", "LOCAL:x\tQ1", "d1", operation="merge")

        assert _violations() == []

    def test_derivation_local_declared_by_addition_list_then_no_violation(self):
        CurationEntry.objects.create(
            list_name="genre_additions",
            key="LOCAL:x",
            values={
                "item_id": "LOCAL:x",
                "is_overview": False,
                "label": "x",
                "decision_id": "add-x",
                "decision_source": "gold",
                "reason": "r",
            },
            reason="r",
        )
        _root("LOCAL:x")
        _edge("derivation", "LOCAL:x", "Q1")

        assert _violations() == []

    def test_derivation_naming_undeclared_local_then_violation(self):
        _edge("derivation", "LOCAL:x", "Q1")

        assert _kinds() == ["undeclared_local"]

    def test_merge_local_declared_by_genre_addition_then_no_violation(self):
        _local("LOCAL:x", "genre", "d1")
        _graph("genre_merges", "LOCAL:x\tQ1", "d2", operation="merge")

        assert _violations() == []


class TestLocalGenreGuards(AppTestCase):
    def _held(self, item_id="LOCAL:x"):

        ModelFixtureFactory(None).create_genre("X", wikidata_id=item_id)
        CurationEntry.objects.create(
            list_name="genre_additions",
            key=item_id,
            values={
                "item_id": item_id,
                "is_overview": False,
                "label": "x",
                "decision_id": "add-x",
                "decision_source": "gold",
                "reason": "r",
            },
            reason="r",
        )
        _root(item_id)

    def test_unplaced_declared_local_then_violation(self):
        CurationEntry.objects.create(
            list_name="genre_additions",
            key="LOCAL:x",
            values={
                "item_id": "LOCAL:x",
                "is_overview": False,
                "label": "x",
                "decision_id": "add-x",
                "decision_source": "gold",
                "reason": "r",
            },
            reason="r",
        )

        assert [v.kind for v in _violations()] == ["local_addition_unplaced"]

    def test_deleting_addition_of_held_genre_then_conflict(self):

        self._held()
        entry = CurationEntry.objects.get(list_name="genre_additions", key="LOCAL:x")

        assert "LOCAL:x" in find_graph_removal_error(CurationEntry.objects.filter(), entry)

    def test_deleting_root_of_held_genre_then_conflict(self):

        self._held()
        entry = CurationEntry.objects.get(list_name="global_roots", key="LOCAL:x")

        assert "LOCAL:x" in find_graph_removal_error(CurationEntry.objects.filter(), entry)

    def test_deleting_addition_without_genre_then_allowed(self):

        self._held()

        Genre.objects.filter(wikidata_id="LOCAL:x").delete()
        CurationEntry.objects.filter(list_name="global_roots", key="LOCAL:x").delete()
        entry = CurationEntry.objects.get(list_name="genre_additions", key="LOCAL:x")

        assert find_graph_removal_error(CurationEntry.objects.filter(), entry) is None


class TestGenreAdditionsKinds(AppTestCase):
    def test_non_overview_addition_then_counted_as_global_genre_but_overview_not(self):
        _graph("genre_additions", "LOCAL:g", "d1", is_overview=False, label="G")
        _graph("genre_additions", "LOCAL:o", "d2", is_overview=True, label="O")

        known = known_global_genres(CurationEntry.objects.filter(), {"LOCAL:g", "LOCAL:o"})

        assert known == {"LOCAL:g"}

    def test_kinds_then_derived_from_is_overview(self):
        _graph("genre_additions", "LOCAL:g", "d1", is_overview=False, label="G")
        _graph("genre_additions", "LOCAL:o", "d2", is_overview=True, label="O")

        kinds = known_kinds(CurationEntry.objects.filter(), {"LOCAL:g", "LOCAL:o"})

        assert (kinds["LOCAL:g"], kinds["LOCAL:o"]) == ("genre", "overview")

    def test_non_overview_with_wikidata_id_then_row_refused(self):
        response = self.api_client.post(
            path=reverse("curation-entries", kwargs={"list_name": "genre_additions"}),
            data={
                "row": {
                    "item_id": "Q5",
                    "is_overview": False,
                    "label": "X",
                    "reason": "r",
                    "decision_id": "d",
                    "decision_source": "gold",
                }
            },
            format="json",
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST


OVERVIEW_A, OVERVIEW_B, GRAPH_GENRE = "Q999992001", "Q999992002", "Q999992003"


def _store_contract_6_graph() -> None:
    """Two overviews and one genre; an overview's node row has state "regional", only `isOverview` tells."""

    def provenance(decision: str) -> dict[str, str]:
        return {"decisionId": decision, "source": "fixture:rule-set", "rationale": "Synthetic test decision."}

    def overview(node_id: str) -> dict:
        return {
            "id": node_id,
            "name": node_id,
            "isOverview": True,
            "isUmbrella": False,
        }

    payload = {
        "contractVersion": 9,
        "curationExportedOn": "2026-11-14T00:00:00Z",
        "nodes": [
            overview(OVERVIEW_A),
            overview(OVERVIEW_B),
            {"id": GRAPH_GENRE, "name": "Genre", "isOverview": False},
        ],
        "relations": [],
        "globalRoots": [{"nodeId": GRAPH_GENRE, "provenance": provenance("root-genre")}],
    }
    replace_graph(key=DATASET_KEY, payload=payload, expected_revision=None)


class TestOverviewKindFromGraph(AppTestCase):
    def test_graph_overview_classified_under_graph_overview_then_allowed(self):
        _store_contract_6_graph()
        _edge("classification", OVERVIEW_A, OVERVIEW_B)

        assert _kinds() == []
        assert self.api_client.get(path=reverse("curation-export")).status_code == status.HTTP_200_OK

    def test_listed_overview_classified_under_graph_overview_then_allowed(self):
        _store_contract_6_graph()
        _graph("regional_overview_types", "Q999992009", "d1", overview_type="current")
        _edge("classification", "Q999992009", OVERVIEW_B)

        assert _kinds() == []

    def test_graph_overview_classified_under_graph_genre_then_violation(self):
        _store_contract_6_graph()
        _edge("classification", OVERVIEW_A, GRAPH_GENRE)

        assert _kinds() == ["local_kind"]

    def test_no_stored_graph_then_no_graph_kinds(self):
        assert reference_overview_flags({OVERVIEW_A}) == {}
        _edge("classification", OVERVIEW_A, OVERVIEW_B)

        assert _kinds() == []

    def test_stored_graph_then_flags_cover_active_nodes_only(self):
        _store_contract_6_graph()

        flags = reference_overview_flags({OVERVIEW_A, GRAPH_GENRE})

        assert flags[OVERVIEW_A] is True
        assert flags[GRAPH_GENRE] is False

    def test_stored_graph_not_in_contract_6_then_raises(self):
        _store_contract_6_graph()
        GenreGraphDataset.objects.filter(pk=DATASET_KEY).update(contract_version=5)

        with pytest.raises(GraphValidationError):
            reference_overview_flags({OVERVIEW_A})


class TestIso3166QidViolations(AppTestCase):
    def test_export_rejects_malformed_stored_iso_3166_rows(self):
        for values, error in (
            ({"decision": "map", "wikidata_id": ""}, "Required when decision is map"),
            ({"decision": "unmapped", "wikidata_id": "Q1"}, "Must be empty when decision is unmapped"),
            ({"decision": "map"}, "expected only decision and wikidata_id"),
            ({"decision": "unmapped", "wikidata_id": None}, "Must be a string"),
        ):
            with self.subTest(values=values):
                CurationEntry.objects.filter(list_name="iso_3166_qids").delete()
                CurationEntry.objects.bulk_create(
                    [CurationEntry(list_name="iso_3166_qids", key="IT-TO", values=values, reason="x")]
                )
                response = self.api_client.get(path=reverse("curation-export"))
                assert response.status_code == status.HTTP_409_CONFLICT
                assert error in str(response.json())
