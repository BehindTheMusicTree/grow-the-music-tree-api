from rest_framework import status

from grow.curation.rows import KEY_SEPARATOR, InvalidRow, RowConflict, check_edit
from grow.curation.rule_set import find_rule_set_violations
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from tests.integration.criteria.GenreTestCase import GenreTestCase

SPLIT = "LOCAL:split-node"
COMMERCIAL = "Q777001"
UNDERGROUND = "LOCAL:split-underground"
MERGED = "Q777006"
OTHER = "LOCAL:split-other"


def _canonical_parent(item_id: str, parent: str) -> str:
    return GenreEdgeRule.objects.upsert("classification", item_id, parent, action="assert", reason="r")


def _scene(item_id: str, scene: str) -> dict[str, str]:
    return {"item_id": item_id, "scene": scene, "reason": "r"}


class TestCase(GenreTestCase):
    def setUp(self):
        super().setUp()
        for item_id in (SPLIT, UNDERGROUND, OTHER):
            CurationEntry.objects.upsert(
                "genre_additions",
                {
                    "item_id": item_id,
                    "is_overview": False,
                    "label": item_id,
                    "decision_id": f"add-{item_id}",
                    "decision_source": "gold",
                    "reason": "r",
                },
            )
        # Scenes first: a node still holding a non-scene child can't become a split.
        for item_id, scene in ((COMMERCIAL, "commercial"), (UNDERGROUND, "underground")):
            CurationEntry.objects.upsert("global_genre_scene", _scene(item_id, scene))
        for item_id in (COMMERCIAL, UNDERGROUND):
            _canonical_parent(item_id, SPLIT)

    def test_canonical_parent_directly_under_split_then_invalid_row(self):
        with self.assertRaises(InvalidRow) as raised:
            _canonical_parent("Q777002", SPLIT)

        assert "can't be its direct child" in raised.exception.errors["target_item_id"]

    def test_canonical_parent_under_a_scene_then_created(self):
        assert _canonical_parent("Q777002", COMMERCIAL) == "created"

    def test_second_scene_node_of_same_scene_then_invalid_row(self):
        CurationEntry.objects.upsert("global_genre_scene", _scene("Q777003", "commercial"))

        with self.assertRaises(InvalidRow) as raised:
            _canonical_parent("Q777003", SPLIT)

        assert "already has a commercial scene child" in raised.exception.errors["target_item_id"]

    def test_scene_on_third_child_of_split_then_invalid_row(self):
        GenreEdgeRule.objects.bulk_create(  # bypasses the manager's own split check
            [
                GenreEdgeRule(
                    user=None,
                    relation="classification",
                    item_id="Q777004",
                    target_item_id=SPLIT,
                    action="assert",
                )
            ]
        )

        with self.assertRaises(InvalidRow):
            CurationEntry.objects.upsert("global_genre_scene", _scene("Q777004", "commercial"))

    def test_editing_a_scene_node_then_unchanged(self):
        assert CurationEntry.objects.upsert("global_genre_scene", _scene(COMMERCIAL, "commercial")) == "unchanged"

    def test_scene_node_swapping_scene_then_row_conflict(self):
        entry = CurationEntry.objects.get(user=None, list_name="global_genre_scene", key=COMMERCIAL)

        with self.assertRaises(RowConflict):
            check_edit(
                CurationEntry.objects.filter(user=None),
                "global_genre_scene",
                _scene(COMMERCIAL, "underground"),
                entry.pk,
            )

    def test_admin_reparent_onto_split_then_400_and_no_rule(self):
        split = self.model_fixture_factory.create_genre("Split", wikidata_id=SPLIT)
        genre = self.model_fixture_factory.create_genre("Rave", wikidata_id="Q777005")

        response = self._put_genre(genre.uuid, data={"name": "Rave", "parent": str(split.uuid)})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not GenreEdgeRule.objects.filter(user=None, item_id="Q777005").exists()

    def _merge(self, source: str, target: str) -> None:
        CurationEntry.objects.upsert(
            "genre_merges",
            {
                "source_item_id": source,
                "target_item_id": target,
                "decision_id": f"merge-{source}",
                "decision_source": "gold",
                "reason": "r",
            },
        )

    def _rule_set_kinds(self) -> set[str]:
        violations = find_rule_set_violations(
            CurationEntry.objects.filter(user=None), GenreEdgeRule.objects.filter(user=None)
        )
        return {v.kind for v in violations}

    def test_merge_chain_resolves_to_its_end_under_split_then_created(self):
        self._merge(UNDERGROUND, OTHER)
        self._merge(OTHER, MERGED)

        assert _canonical_parent(MERGED, SPLIT) == "created"

    def test_merged_source_stands_for_its_target_under_split_then_created(self):
        self._merge(UNDERGROUND, MERGED)

        assert _canonical_parent(MERGED, SPLIT) == "created"

    def test_stored_merged_child_under_split_then_no_scene_split(self):
        self._merge(UNDERGROUND, MERGED)
        GenreEdgeRule.objects.bulk_create(  # the stored shape of the staging 409: the target placed by a rule
            [GenreEdgeRule(user=None, relation="classification", item_id=MERGED, target_item_id=SPLIT, action="assert")]
        )

        assert "scene_split" not in self._rule_set_kinds()

    def test_merge_cycle_then_merge_cycle_violation(self):
        first, second = "LOCAL:merge-a", "LOCAL:merge-b"
        CurationEntry.objects.bulk_create(
            [
                CurationEntry(
                    user=None,
                    list_name="genre_merges",
                    key=f"{source}{KEY_SEPARATOR}{target}",
                    values={"decision_id": f"cycle-{source}", "decision_source": "gold"},
                    reason="r",
                )
                for source, target in ((first, second), (second, first))
            ]
        )

        assert "merge_cycle" in self._rule_set_kinds()

    def test_merged_sources_with_different_scenes_then_scene_conflict(self):
        self._merge(UNDERGROUND, MERGED)
        CurationEntry.objects.upsert("global_genre_scene", _scene(OTHER, "commercial"))
        self._merge(OTHER, MERGED)

        assert "scene_conflict" in self._rule_set_kinds()
