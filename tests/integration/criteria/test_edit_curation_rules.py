from django.urls import reverse
from django.utils.text import slugify
from rest_framework import status

from grow.curation.admin_rules import admin_provenance, upsert_admin_rule
from grow.genre_graph.models import GenreClassificationParent
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from tests.integration.criteria.GenreTestCase import GenreTestCase
from tests.utils.song_graph import install_graph_from_parents

REASON = "grow admin edit by admin"


def _published_parents(genre) -> set:
    return set(GenreClassificationParent.objects.filter(child_id=genre.pk).values_list("parent_id", flat=True))


def _rows(list_name: str) -> list[dict]:
    return [entry.row for entry in CurationEntry.objects.filter(list_name=list_name, key__startswith="Q888")]


def _edges(relation: str | None = None) -> list[tuple]:
    """`(item_id, target_item_id, action)` of the test genres' edge rules."""
    rules = GenreEdgeRule.objects.filter(item_id__startswith="Q888").order_by("item_id", "target_item_id")
    if relation:
        rules = rules.filter(relation=relation)
    return [(r.item_id, r.target_item_id, r.action) for r in rules]


def _roots() -> list[str]:
    """The test genres' accepted canonical roots (the `global_roots` list)."""
    keys = CurationEntry.objects.filter(list_name="global_roots", key__startswith="Q888")
    return sorted(keys.values_list("key", flat=True))


class TestCase(GenreTestCase):
    def setUp(self):
        super().setUp()
        self.rock = self.model_fixture_factory.create_genre("Rock", wikidata_id="Q888001")
        self.punk = self.model_fixture_factory.create_genre("Punk", wikidata_id="Q888002")
        # The migrations seed curated `LOCAL:` nodes: the assertions only look at the ones a test adds.
        self.seeded_locals = set(CurationEntry.objects.filter(key__startswith="LOCAL:").values_list("key", flat=True))

    def test_list_by_wikidata_id_then_genre_with_its_qid(self):
        self._list_genres(wikidata_id="Q888002")

        assert [(g["name"], g["wikidataId"]) for g in self.results] == [("Punk", "Q888002")]

    def test_rename_then_label_override_and_still_locked(self):
        assert self._put_genre(self.punk.uuid, data={"name": "Punk rock"}).status_code == status.HTTP_200_OK

        assert _rows("label_overrides") == [{"item_id": "Q888002", "display_label": "Punk rock", "reason": REASON}]
        assert Genre.objects.get(pk=self.punk.pk).is_manually_edited

    def test_rename_twice_then_one_rule_with_latest_name(self):
        self._put_genre(self.punk.uuid, data={"name": "Punk rock"})
        self._put_genre(self.punk.uuid, data={"name": "Punk music"})

        assert [r["display_label"] for r in _rows("label_overrides")] == ["Punk music"]

    def test_global_reparent_then_classification_assert(self):
        response = self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(self.rock.uuid)})

        assert response.status_code == status.HTTP_200_OK
        assert _edges("classification") == [("Q888002", "Q888001", "assert")]
        assert GenreEdgeRule.objects.get(item_id="Q888002").reason == REASON

    def test_reparent_onto_prohibited_parent_then_prohibit_replaced_by_assert(self):
        GenreEdgeRule.objects.upsert("classification", "Q888002", "Q888001", action="prohibit", reason=REASON)

        response = self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(self.rock.uuid)})

        assert response.status_code == status.HTTP_200_OK
        assert _edges("classification") == [("Q888002", "Q888001", "assert")]

    def _make_root(self, genre):
        return self._put_genre(genre.uuid, data={"name": genre.name, "parent": None})

    def test_make_root_then_root_with_accepted_rule_and_canonical_parent_dropped(self):
        self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(self.rock.uuid)})

        response = self._make_root(self.punk)

        assert response.status_code == status.HTTP_200_OK
        punk = Genre.objects.get(pk=self.punk.pk)
        assert punk.parent_id is None
        assert punk.is_manually_edited
        assert not punk.is_unaccepted_root
        assert _edges("classification") == []
        assert _roots() == ["Q888002"]
        entries = HistoryEntry.objects.filter(
            action=HistoryAction.PARENT_CHANGED, content_uuid=punk.uuid, new_value=None
        )
        assert [(e.old_value, e.actor_id is not None) for e in entries] == [("Rock", True)]

    def test_make_root_clears_unaccepted_root_flag(self):
        self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(self.rock.uuid)})
        self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(self.rock.uuid)})
        Genre.objects.filter(pk=self.punk.pk).update(is_unaccepted_root=True)

        assert self._make_root(self.punk).status_code == status.HTTP_200_OK

        assert not Genre.objects.get(pk=self.punk.pk).is_unaccepted_root

    def test_make_root_then_reparent_then_accepted_rule_dropped(self):
        self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(self.rock.uuid)})
        self._make_root(self.punk)

        response = self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(self.rock.uuid)})

        assert response.status_code == status.HTTP_200_OK
        assert _edges("classification") == [("Q888002", "Q888001", "assert")]

    def test_reparent_accepted_root_then_accepted_rule_dropped(self):
        self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(self.rock.uuid)})
        self._make_root(self.punk)
        assert _roots() == ["Q888002"]

        response = self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(self.rock.uuid)})

        assert response.status_code == status.HTTP_200_OK
        assert _roots() == []
        assert _edges("classification") == [("Q888002", "Q888001", "assert")]

    def test_make_root_of_app_created_genre_then_400_without_rule(self):
        local = self.model_fixture_factory.create_genre("Local genre", parent=self.rock)
        install_graph_from_parents()

        roots_before = CurationEntry.objects.filter(list_name="global_roots").count()

        assert self._make_root(local).status_code == status.HTTP_400_BAD_REQUEST

        assert CurationEntry.objects.filter(list_name="global_roots").count() == roots_before

    def test_make_root_of_root_then_noop_without_rule(self):
        response = self._make_root(self.rock)

        assert response.status_code == status.HTTP_200_OK
        assert _edges("classification") == []

    def test_make_root_of_regional_genre_then_400_and_rolled_back(self):
        region = self.model_fixture_factory.create_genre("Music of Peru", wikidata_id="Q888004", tree_name="regional")
        huayno = self.model_fixture_factory.create_genre(
            "Huayno", wikidata_id="Q888005", tree_name="regional", parent=region
        )
        install_graph_from_parents()

        response = self._make_root(huayno)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert region.pk in _published_parents(huayno)

    def test_make_root_of_excluded_genre_then_400(self):
        punk = self.model_fixture_factory.create_genre("Pop punk", wikidata_id="Q888003", parent=self.rock)
        install_graph_from_parents()
        Genre.objects.filter(pk=punk.pk).update(is_excluded=True)

        response = self._make_root(punk)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert _edges("classification") == []

    def _additions(self) -> dict[str, str]:
        entries = CurationEntry.objects.filter(list_name="genre_additions", key__startswith="LOCAL:")
        return {e.key: e.row["label"] for e in entries if e.key not in self.seeded_locals}

    def _local_edges(self) -> list[tuple]:
        rules = GenreEdgeRule.objects.filter().order_by("item_id", "target_item_id")
        return [
            (r.item_id, r.target_item_id)
            for r in rules
            if r.item_id.startswith(("Q888", "LOCAL:")) and r.item_id not in self.seeded_locals and r.action == "assert"
        ]

    def test_reparent_under_genre_without_item_id_then_400_and_nothing_written(self):
        mine = self.model_fixture_factory.create_genre("Mine", parent=self.rock)

        response = self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(mine.uuid)})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert Genre.objects.get(pk=self.punk.pk).parent_id is None
        assert self._additions() == {}
        assert self._local_edges() == []

    def _local_genre(self, name: str, parent: Genre) -> Genre:
        """A `LOCAL:` genre as the import of a curated creation leaves it."""
        item_id = f"LOCAL:{slugify(name)}"
        genre = self.model_fixture_factory.create_genre(name, wikidata_id=item_id, parent=parent)
        upsert_admin_rule(
            "genre_additions",
            {"item_id": item_id, "is_overview": False, "label": name},
            self.admin,
            provenance=admin_provenance(self.admin, "genre-addition"),
        )
        GenreEdgeRule.objects.upsert("classification", item_id, parent.wikidata_id, action="assert", reason=REASON)
        return genre

    def test_rename_local_genre_then_addition_label_updated_and_id_kept(self):
        local = self._local_genre("Local genre", self.rock)

        assert self._put_genre(local.uuid, data={"name": "Renamed"}).status_code == status.HTTP_200_OK

        assert Genre.objects.get(pk=local.pk).wikidata_id == "LOCAL:local-genre"
        assert self._additions() == {"LOCAL:local-genre": "Renamed"}

    def _outer_inner_punk(self) -> tuple[Genre, Genre]:
        outer = self._local_genre("Outer", self.rock)
        inner = self._local_genre("Inner", outer)
        self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(inner.uuid)})
        return outer, inner

    def test_delete_local_genre_then_children_edges_repointed_and_addition_dropped(self):
        _, inner = self._outer_inner_punk()

        Genre.objects.delete_instance(Genre.objects.get(pk=inner.pk), actor=self.admin)

        assert self._additions() == {"LOCAL:outer": "Outer"}
        assert self._local_edges() == [("LOCAL:outer", "Q888001"), ("Q888002", "LOCAL:outer")]

    def test_delete_local_genre_then_essential_songs_rules_dropped(self):
        local = self._local_genre("Local genre", self.rock)
        song = self.model_fixture_factory.create_song(
            "Song", None, musicbrainz_recording_id="11111111-1111-4111-8111-111111111111"
        )
        Genre.objects.update_instance(local, actor=self.admin, essential_songs=[song])
        assert CurationEntry.objects.filter(list_name="essential_songs", key__startswith=local.wikidata_id).exists()

        Genre.objects.delete_instance(Genre.objects.get(pk=local.pk), actor=self.admin)

        assert not CurationEntry.objects.filter(list_name="essential_songs").exists()

    def test_delete_chained_local_genres_then_child_spliced_to_nearest_surviving_ancestor(self):
        outer, inner = self._outer_inner_punk()

        Genre.objects.delete_instances(
            [Genre.objects.get(pk=outer.pk), Genre.objects.get(pk=inner.pk)], actor=self.admin
        )

        assert self._additions() == {}
        assert self._local_edges() == [("Q888002", "Q888001")]

    def test_delete_local_root_genre_then_children_become_accepted_roots(self):
        local = self.model_fixture_factory.create_genre("Local genre", wikidata_id="LOCAL:local-genre")
        upsert_admin_rule(
            "genre_additions",
            {"item_id": "LOCAL:local-genre", "is_overview": False, "label": "Local genre"},
            self.admin,
            provenance=admin_provenance(self.admin, "genre-addition"),
        )
        self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(local.uuid)})

        Genre.objects.delete_instance(Genre.objects.get(pk=local.pk), actor=self.admin)

        assert self._additions() == {}
        assert self._local_edges() == []
        assert _roots() == ["Q888002"]

    def test_export_with_local_genre_then_200_and_dangling_local_edge_then_409(self):
        local = self._local_genre("Local genre", self.rock)
        self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(local.uuid)})

        assert self.api_client.get(path=reverse("curation-export")).status_code == status.HTTP_200_OK

        GenreEdgeRule.objects.filter(item_id="Q888002").update(target_item_id="LOCAL:ghost")
        assert self.api_client.get(path=reverse("curation-export")).status_code == status.HTTP_409_CONFLICT

    def test_regional_reparent_then_400(self):
        region = self.model_fixture_factory.create_genre("Music of Peru", wikidata_id="Q888004", tree_name="regional")
        huayno = self.model_fixture_factory.create_genre("Huayno", wikidata_id="Q888005", tree_name="regional")

        response = self._put_genre(huayno.uuid, data={"name": "Huayno", "parent": str(region.uuid)})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert Genre.objects.get(pk=huayno.pk).parent_id is None

    def test_app_created_genre_edit_then_locked_without_rule(self):
        local = self.model_fixture_factory.create_genre("Local genre")

        assert self._put_genre(local.uuid, data={"name": "Local genre 2"}).status_code == status.HTTP_200_OK

        assert Genre.objects.get(pk=local.pk).is_manually_edited
        assert not CurationEntry.objects.filter(list_name="label_overrides", values__display_label="Local genre 2")

    def test_accept_root_then_global_roots(self):
        Genre.objects.filter(pk=self.punk.pk).update(is_unaccepted_root=True)

        response = self.api_client.post(
            path=reverse("genre-list") + "unaccepted-roots/accept/",
            data={"genres": [{"uuid": str(self.punk.uuid)}]},
            format="json",
        )

        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert _edges("classification") == []
        assert _roots() == ["Q888002"]

    def test_exclude_then_category_list(self):
        assert self._post_genre_exclude(self.punk.uuid, "technique").status_code == status.HTTP_200_OK

        assert _rows("technique_genres") == [{"item_id": "Q888002", "reason": REASON}]

    def test_exclude_without_or_with_unknown_category_then_400(self):
        for category in (None, "nope"):
            response = self._post_genre_exclude(self.punk.uuid, category)

            assert response.status_code == status.HTTP_400_BAD_REQUEST, category
        assert not Genre.objects.get(pk=self.punk.pk).is_excluded

    def test_exclude_into_conflicting_list_then_400_and_rolled_back(self):
        CurationEntry.objects.upsert("theme_genres", {"item_id": "Q888002", "reason": "x"})

        response = self._post_genre_exclude(self.punk.uuid, "duplicate")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "theme_genres" in str(response.json())
        assert not Genre.objects.get(pk=self.punk.pk).is_excluded

    def test_synthetic_local_genre_rename_then_locked_without_rule(self):
        grouping = self.model_fixture_factory.create_genre("Dub grouping", wikidata_id="LOCAL:dub-888")

        assert self._put_genre(grouping.uuid, data={"name": "Dub"}).status_code == status.HTTP_200_OK

        assert Genre.objects.get(pk=grouping.pk).is_manually_edited
        assert not CurationEntry.objects.filter(key="LOCAL:dub-888").exists()

    def test_reparent_under_excluded_genre_then_400(self):
        Genre.objects.filter(pk=self.rock.pk).update(is_excluded=True)

        response = self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(self.rock.uuid)})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert _edges("classification") == []

    def test_exclude_genre_referenced_by_parent_rule_then_400(self):
        self._put_genre(self.punk.uuid, data={"name": "Punk", "parent": str(self.rock.uuid)})

        for genre in (self.rock, self.punk):
            response = self._post_genre_exclude(genre.uuid, "theme")

            assert response.status_code == status.HTTP_400_BAD_REQUEST
            assert "classification" in str(response.json())
            assert not Genre.objects.get(pk=genre.pk).is_excluded

    def test_exclude_unknown_genre_then_404(self):
        response = self._post_genre_exclude("00000000-0000-0000-0000-000000000000", None)

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_side_to_pop_then_pop_side_rule_locked_and_history(self):
        pop_punk = self.model_fixture_factory.create_genre("Pop punk", wikidata_id="Q888003", parent=self.rock)
        install_graph_from_parents()

        response = self._put_genre(pop_punk.uuid, data={"name": "Pop punk", "side": "pop"})

        assert response.status_code == status.HTTP_200_OK
        assert _rows("global_genre_pop_side") == [
            {"root_item_id": "Q888001", "pop_child_item_id": "Q888003", "reason": REASON}
        ]
        genre = Genre.objects.get(pk=pop_punk.pk)
        assert genre.side == "pop"
        assert genre.is_manually_edited
        history = HistoryEntry.objects.filter(action=HistoryAction.SIDE_CHANGED).get()
        assert (history.old_value, history.new_value) == ("core", "pop")

    def test_side_back_to_core_then_pop_side_rule_deleted(self):
        pop_punk = self.model_fixture_factory.create_genre("Pop punk", wikidata_id="Q888003", parent=self.rock)
        install_graph_from_parents()
        self._put_genre(pop_punk.uuid, data={"name": "Pop punk", "side": "pop"})

        response = self._put_genre(pop_punk.uuid, data={"name": "Pop punk", "side": "core"})

        assert response.status_code == status.HTTP_200_OK
        assert _rows("global_genre_pop_side") == []
        assert Genre.objects.get(pk=pop_punk.pk).side == "core"

    def test_side_to_pop_on_local_grouping_then_rule_with_local_ids(self):
        grouping = self.model_fixture_factory.create_genre("Rock grouping", wikidata_id="LOCAL:rock-888")
        pop = self.model_fixture_factory.create_genre("Pop rock", wikidata_id="LOCAL:pop-rock-888", parent=grouping)
        install_graph_from_parents()

        assert self._put_genre(pop.uuid, data={"name": "Pop rock", "side": "pop"}).status_code == status.HTTP_200_OK

        assert CurationEntry.objects.filter(
            list_name="global_genre_pop_side", key="LOCAL:rock-888\tLOCAL:pop-rock-888"
        ).exists()

    def test_second_pop_child_then_400_and_rolled_back(self):
        pop_punk = self.model_fixture_factory.create_genre("Pop punk", wikidata_id="Q888003", parent=self.rock)
        soft_rock = self.model_fixture_factory.create_genre("Soft rock", wikidata_id="Q888004", parent=self.rock)
        install_graph_from_parents()
        self._put_genre(pop_punk.uuid, data={"name": "Pop punk", "side": "pop"})

        response = self._put_genre(soft_rock.uuid, data={"name": "Soft rock", "side": "pop"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert Genre.objects.get(pk=soft_rock.pk).side != "pop"
        assert [r["pop_child_item_id"] for r in _rows("global_genre_pop_side")] == ["Q888003"]

    def test_side_to_pop_off_root_child_then_400(self):
        pop_punk = self.model_fixture_factory.create_genre("Pop punk", wikidata_id="Q888003", parent=self.rock)
        skate_punk = self.model_fixture_factory.create_genre("Skate punk", wikidata_id="Q888004", parent=pop_punk)
        install_graph_from_parents()

        response = self._put_genre(skate_punk.uuid, data={"name": "Skate punk", "side": "pop"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert _rows("global_genre_pop_side") == []

    def test_side_to_pop_under_mainstream_pop_root_then_400(self):
        mainstream = self.model_fixture_factory.create_genre("Mainstream Pop", wikidata_id="Q888010")
        teen_pop = self.model_fixture_factory.create_genre("Teen pop", wikidata_id="Q888011", parent=mainstream)
        install_graph_from_parents()

        response = self._put_genre(teen_pop.uuid, data={"name": "Teen pop", "side": "pop"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "side" in str(response.json())
        assert Genre.objects.get(pk=teen_pop.pk).side != "pop"
        assert _rows("global_genre_pop_side") == []

    def test_side_to_pop_after_unpublished_reparent_then_400_without_rule(self):
        pop_punk = self.model_fixture_factory.create_genre("Pop punk", wikidata_id="Q888003", parent=self.rock)
        other = self.model_fixture_factory.create_genre("Other root", wikidata_id="Q888020")

        self._assert_pop_refused_after_move(pop_punk, moved=pop_punk, parent=str(other.uuid))

    def test_side_to_pop_after_unpublished_make_root_then_400_without_rule(self):
        pop_punk = self.model_fixture_factory.create_genre("Pop punk", wikidata_id="Q888003", parent=self.rock)

        self._assert_pop_refused_after_move(pop_punk, moved=pop_punk, parent=None)

    def test_side_to_pop_after_unpublished_root_reparent_then_400_without_rule(self):
        pop_punk = self.model_fixture_factory.create_genre("Pop punk", wikidata_id="Q888003", parent=self.rock)
        other = self.model_fixture_factory.create_genre("Other root", wikidata_id="Q888020")

        self._assert_pop_refused_after_move(pop_punk, moved=self.rock, parent=str(other.uuid))

    def _assert_pop_refused_after_move(self, genre, *, moved, parent):
        response = self._put_genre(moved.uuid, data={"name": moved.name, "parent": parent})
        assert response.status_code == status.HTTP_200_OK

        response = self._put_genre(genre.uuid, data={"name": genre.name, "side": "pop"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert Genre.objects.get(pk=genre.pk).side != "pop"
        assert _rows("global_genre_pop_side") == []

    def test_side_to_pop_on_unpublished_genre_then_400_without_rule(self):
        mine = self.model_fixture_factory.create_genre("My pop", parent=self.rock)

        response = self._put_genre(mine.uuid, data={"name": "My pop", "side": "pop"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert Genre.objects.get(pk=mine.pk).side != "pop"
        assert _rows("global_genre_pop_side") == []

    def _published_under_rock(self, **punk_kwargs):
        techno = self.model_fixture_factory.create_genre("Techno", wikidata_id="Q888003")
        punk = self.model_fixture_factory.create_genre("Pogo", wikidata_id="Q888006", parent=self.rock, **punk_kwargs)
        install_graph_from_parents()
        return punk, techno

    def _reparent(self, genre, parent):
        return self._put_genre(genre.uuid, data={"name": genre.name, "parent": parent and str(parent.uuid)})

    def test_reparent_to_published_parent_then_noop(self):
        punk, _ = self._published_under_rock()
        history = HistoryEntry.objects.count()

        assert self._reparent(punk, self.rock).status_code == status.HTTP_200_OK

        assert _edges("classification") == []
        assert HistoryEntry.objects.count() == history
        assert not Genre.objects.get(pk=punk.pk).is_manually_edited

    def test_make_root_of_unplaced_genre_then_accepted_root(self):
        assert self._reparent(self.punk, None).status_code == status.HTTP_200_OK

        assert _roots() == ["Q888002"]

    def test_reparent_published_genre_then_former_parent_prohibited(self):
        punk, techno = self._published_under_rock()

        assert self._reparent(punk, techno).status_code == status.HTTP_200_OK

        assert _edges("classification") == [
            ("Q888006", "Q888001", "prohibit"),
            ("Q888006", "Q888003", "assert"),
        ]
        assert _published_parents(punk) == {self.rock.pk}

        assert self._reparent(punk, self.rock).status_code == status.HTTP_200_OK

        assert _edges("classification") == [("Q888006", "Q888001", "assert")]

    def test_reparent_under_descendant_by_curation_only_then_400(self):
        assert self._reparent(self.punk, self.rock).status_code == status.HTTP_200_OK

        response = self._reparent(self.rock, self.punk)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert self.bad_request_result_field_errors[0]["message"] == "Cannot reference a descendant of the object."
        assert _edges("classification") == [("Q888002", "Q888001", "assert")]

    def test_swap_parent_and_child_in_two_steps_before_import(self):
        punk, _ = self._published_under_rock()

        assert self._reparent(punk, None).status_code == status.HTTP_200_OK
        assert self._reparent(self.rock, punk).status_code == status.HTTP_200_OK

        assert _edges("classification") == [("Q888001", "Q888006", "assert")]

    def test_reparent_pop_side_genre_then_400(self):
        punk, techno = self._published_under_rock()
        assert self._put_genre(punk.uuid, data={"name": punk.name, "side": "pop"}).status_code == status.HTTP_200_OK

        response = self._reparent(punk, techno)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "set its side to core first" in self.bad_request_result_field_errors[0]["message"]
        assert _edges("classification") == []

    def test_reparent_genre_unknown_to_curation_then_400(self):
        mine = self.model_fixture_factory.create_genre("Mine")

        response = self._reparent(mine, self.rock)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "unknown to curation" in self.bad_request_result_field_errors[0]["message"]

    def test_regional_reparent_to_published_parent_then_noop(self):
        region = self.model_fixture_factory.create_genre("Music of Peru", wikidata_id="Q888004", tree_name="regional")
        huayno = self.model_fixture_factory.create_genre(
            "Huayno", wikidata_id="Q888005", tree_name="regional", parent=region
        )
        install_graph_from_parents()
        lonely = self.model_fixture_factory.create_genre("Yaravi", wikidata_id="Q888007", tree_name="regional")

        assert self._reparent(huayno, region).status_code == status.HTTP_200_OK
        assert self._reparent(huayno, None).status_code == status.HTTP_400_BAD_REQUEST
        assert self._reparent(lonely, None).status_code == status.HTTP_200_OK
        assert _edges("classification") == []
        assert not Genre.objects.get(pk=lonely.pk).is_manually_edited
        assert not Genre.objects.get(pk=huayno.pk).is_manually_edited

    def test_reparent_and_rename_then_parent_changed_recorded_first(self):
        punk, techno = self._published_under_rock()

        response = self._put_genre(punk.uuid, data={"name": "Pogo punk", "parent": str(techno.uuid)})

        assert response.status_code == status.HTTP_200_OK
        entries = HistoryEntry.objects.filter(
            content_uuid=punk.uuid, action__in=[HistoryAction.PARENT_CHANGED, HistoryAction.RENAMED]
        ).order_by("created_on", "pk")
        assert [(e.action, e.old_value) for e in entries] == [
            (HistoryAction.PARENT_CHANGED, "Rock"),
            (HistoryAction.RENAMED, "Pogo"),
        ]
