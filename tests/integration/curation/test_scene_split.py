from rest_framework import status

from grow.curation.rows import InvalidRow, RowConflict, check_edit
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from tests.integration.criteria.GenreTestCase import GenreTestCase
from tests.utils.song_graph import install_graph_from_legacy_links

SPLIT = "LOCAL:split-node"
COMMERCIAL = "Q777001"
UNDERGROUND = "LOCAL:split-underground"


def _canonical_parent(item_id: str, parent: str) -> str:
    return GenreEdgeRule.objects.upsert("classification", item_id, parent, action="assert", reason="r")


def _scene(item_id: str, scene: str) -> dict[str, str]:
    return {"item_id": item_id, "scene": scene, "reason": "r"}


class TestCase(GenreTestCase):
    def setUp(self):
        super().setUp()
        for item_id in (SPLIT, UNDERGROUND):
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
        install_graph_from_legacy_links()

        response = self._put_genre(genre.uuid, data={"name": "Rave", "parent": str(split.uuid)})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert b"place it under one of the two scenes" in response.content
        assert not GenreEdgeRule.objects.filter(user=None, item_id="Q777005").exists()
