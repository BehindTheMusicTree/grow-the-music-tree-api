from importlib import import_module

from django.apps import apps
from django.urls import reverse
from rest_framework import status
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException

from grow.curation.rows import InvalidRow
from grow.genre_graph.service import song_genre
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.song.SongCurationManager import SongCurationManager
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_song_graph

migration = import_module("grow.migrations.0065_curation_list_renames_and_precedence_qids")
MB_ID = "11111111-1111-4111-8111-111111111111"


class TestCase(AppTestCase):
    def _genre(self, name: str, wikidata_id: str, **kwargs):
        return self.model_fixture_factory.create_genre(name, wikidata_id=wikidata_id, **kwargs)

    def _umbrella_row(self, wikidata_id: str) -> dict[str, str]:
        return {"item_id": wikidata_id, "reason": "r"}

    def test_assign_umbrella_genre_then_200_with_umbrella_warning(self):
        techno = self._genre("Techno", "Q9", is_umbrella=True)
        detroit = self._genre("Detroit techno", "Q10", parent=techno)
        install_song_graph(
            {techno: [], detroit: []}, node_overrides={techno: {"isUmbrella": True}}, regional={detroit: techno}
        )
        song = self.model_fixture_factory.create_song("Song", None, musicbrainz_recording_id=MB_ID)

        response = self.api_client.post(
            path=reverse("song-assign-genre"),
            data={"songs": [str(song.uuid)], "genre": str(techno.uuid)},
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["warning"] == "umbrella"
        assert response.json()["previous"] == [{"uuid": str(song.uuid), "genre": None, "undoable": False}]
        assert CurationEntry.objects.get(list_name="song_genre", key=MB_ID).row["genre_item_id"] == "Q9"
        assert song_genre(song) == techno

    def test_assign_leaf_genre_then_no_warning(self):
        leaf = self._genre("Brostep", "Q1")
        install_song_graph({leaf: []})
        song = self.model_fixture_factory.create_song("Song", None, musicbrainz_recording_id=MB_ID)

        response = self.api_client.post(
            path=reverse("song-assign-genre"),
            data={"songs": [str(song.uuid)], "genre": str(leaf.uuid)},
            format="json",
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["warning"] is None

    def test_umbrella_entry_for_leaf_then_invalid_row(self):
        self._genre("Brostep", "Q1")

        with self.assertRaises(InvalidRow) as raised:
            CurationEntry.objects.upsert("umbrella_stylistic_genres", self._umbrella_row("Q1"))

        assert "no sub-genre" in str(raised.exception.errors)

    def test_umbrella_entry_for_genre_with_child_then_created(self):
        techno = self._genre("Techno", "Q9")
        self._genre("Detroit techno", "Q10", parent=techno)

        assert CurationEntry.objects.upsert("umbrella_stylistic_genres", self._umbrella_row("Q9")) == "created"

    def test_umbrella_entry_for_graph_genre_follows_graph_children(self):
        techno = self._genre("Techno", "Q9")
        house = self._genre("House", "Q8")
        detroit = self._genre("Detroit techno", "Q10", parent=house)
        install_song_graph({techno: [], house: [], detroit: []}, classifications=[(detroit, techno)])

        with self.assertRaises(InvalidRow):
            CurationEntry.objects.upsert("umbrella_stylistic_genres", self._umbrella_row("Q8"))
        assert CurationEntry.objects.upsert("umbrella_stylistic_genres", self._umbrella_row("Q9")) == "created"

    def test_non_overview_umbrella_with_classification_child_keeps_its_flag(self):
        techno = self._genre("Techno", "Q9", is_umbrella=True)
        detroit = self._genre("Detroit techno", "Q10", parent=techno)
        install_song_graph({techno: [], detroit: []}, classifications=[(detroit, techno)])

        techno.refresh_from_db()
        assert techno.is_umbrella is True

    def test_umbrella_entry_for_graph_genre_with_child_lacking_a_node_then_created(self):
        techno = self._genre("Techno", "Q9")
        install_song_graph({techno: []})
        self._genre("Detroit techno", "Q10", parent=techno)

        assert CurationEntry.objects.upsert("umbrella_stylistic_genres", self._umbrella_row("Q9")) == "created"

    def test_umbrella_entry_for_unknown_genre_then_created(self):
        assert CurationEntry.objects.upsert("umbrella_stylistic_genres", self._umbrella_row("Q404")) == "created"

    def test_songs_filtered_by_umbrella_genre(self):
        techno = self._genre("Techno", "Q9", is_umbrella=True)
        detroit = self._genre("Detroit techno", "Q10", parent=techno)
        coarse = self.model_fixture_factory.create_song("Coarse", techno)
        fine = self.model_fixture_factory.create_song("Fine", detroit)
        install_song_graph(
            {techno: [coarse], detroit: [fine]},
            node_overrides={techno: {"isOverview": True}},
            regional={detroit: techno},
        )

        response = self.api_client.get(path=reverse("song-list"), data={"genre_is_umbrella": "true"})

        assert [r["uuid"] for r in response.json()["results"]] == [str(coarse.uuid)]

    def test_precedence_migration_converts_names_to_qids_and_drops_lineage_pairs(self):
        rock = self._genre("Rock", "Q11399")
        pop = self._genre("Pop", "Q37073")
        self._genre("Pop rock", "Q484641", parent=pop)
        self._genre("Punk rock", "Q3071", parent=rock)
        reason = "r"
        CurationEntry.objects.create(
            user=None,
            list_name="genre_alias",
            key="punk",
            values={"wikidata_genre_name": "Punk rock", "target_item_id": "Q3071"},
        )
        for key in ("pop rock\tpop", "pop rock\trock", "punk\tpop", "punk\trock"):
            CurationEntry.objects.create(user=None, list_name="genre_precedence", key=key, values={}, reason=reason)

        Genre.objects.update(tree_name="canonical")  # migration 0065 predates the rename to `global`
        migration.convert_precedence(apps, None)

        keys = sorted(CurationEntry.objects.filter(list_name="genre_precedence").values_list("key", flat=True))
        assert keys == ["Q3071\tQ37073", "Q484641\tQ11399"]

    def test_precedence_migration_unresolvable_name_then_pair_dropped(self):
        self._genre("Rock", "Q11399")
        self._genre("Pop punk", "Q1", parent=self._genre("Punk rock", "Q3071"))
        for key in ("nope\trock", "pop punk\tpunk rock"):
            CurationEntry.objects.create(user=None, list_name="genre_precedence", key=key, values={}, reason="r")

        Genre.objects.update(tree_name="canonical")  # migration 0065 predates the rename to `global`
        migration.convert_precedence(apps, None)

        assert list(CurationEntry.objects.filter(list_name="genre_precedence").values_list("key", flat=True)) == []

    def test_precedence_migration_music_suffix_then_resolved(self):
        self._genre("Rock music", "Q11399")
        self._genre("Punk rock", "Q3071")
        CurationEntry.objects.create(
            user=None, list_name="genre_precedence", key="punk rock\trock", values={}, reason="r"
        )

        Genre.objects.update(tree_name="canonical")  # migration 0065 predates the rename to `global`
        migration.convert_precedence(apps, None)

        assert list(CurationEntry.objects.filter(list_name="genre_precedence").values_list("key", flat=True)) == [
            "Q3071\tQ11399"
        ]

    def test_assign_genre_deleted_after_loading_then_validation_error(self):
        techno = self._genre("Techno", "Q9", is_umbrella=True)
        song = self.model_fixture_factory.create_song("Song", None, musicbrainz_recording_id=MB_ID)
        techno.delete()

        with self.assertRaises(AppValidationException) as raised:
            SongCurationManager().assign_genre([song], techno, actor=None)

        assert "was deleted" in str(raised.exception.detail)
        assert not CurationEntry.objects.filter(list_name="song_genre").exists()
