from django.urls import reverse
from rest_framework import status

from tests.integration.criteria.GenreTestCase import GenreTestCase
from tests.utils.song_graph import declare_parents, install_song_graph


class TestCase(GenreTestCase):
    def test_list_classification_parents_are_the_graph_parents(self):
        france = self.model_fixture_factory.create_genre("France")
        occitan = self.model_fixture_factory.create_genre("Occitan folk", parent=france)
        overview = self.model_fixture_factory.create_genre("Gascony", parent=france)
        folk = self.model_fixture_factory.create_genre("Gascon folk", parent=occitan)
        install_song_graph(
            {france: [], occitan: [], overview: [], folk: []},
            classifications=[(occitan, france), (overview, france), (folk, occitan), (folk, overview)],
            node_overrides={france: {"isOverview": True}},
        )

        response = self.api_client.get(reverse("genre-list"), {"page_size": 100})

        assert response.status_code == status.HTTP_200_OK
        rows = {row["name"]: row for row in response.json()["results"]}
        assert sorted(parent["name"] for parent in rows["Gascon folk"]["classificationParents"]) == [
            "Gascony",
            "Occitan folk",
        ]
        assert rows["France"]["classificationParents"] == []
        assert all({"parent", "primaryParents", "secondaryParents"}.isdisjoint(row) for row in rows.values())
        assert all(row["hasNameConflict"] is False for row in rows.values())

    def test_name_conflicts_serialize_parents_of_grouped_genres(self):
        france = self.model_fixture_factory.create_genre("France")
        plain = self.model_fixture_factory.create_genre("Folk", parent=france)
        flagged = self.model_fixture_factory.create_genre("Folk (Q1)", parent=france)
        type(flagged).objects.filter(pk=flagged.pk).update(has_name_conflict=True, wikidata_id="Q1")
        flagged.refresh_from_db()
        install_song_graph({france: [], plain: [], flagged: []}, classifications=[(plain, france), (flagged, france)])

        response = self.api_client.get(reverse("genre-name-conflicts"))

        assert response.status_code == status.HTTP_200_OK
        (group,) = response.json()
        assert group["name"] == "Folk"
        assert {genre["name"] for genre in group["genres"]} == {"Folk", "Folk (Q1)"}
        assert all(
            [parent["name"] for parent in genre["classificationParents"]] == ["France"] for genre in group["genres"]
        )

    def test_tag_primary_parent_is_its_tree_parent(self):
        energy = self.model_fixture_factory.create_tag("Energy")
        live = self.model_fixture_factory.create_tag("Live", parent=energy)

        response = self.api_client.get(reverse("tag-list"), {"page_size": 100})

        assert response.status_code == status.HTTP_200_OK
        rows = {row["name"]: row for row in response.json()["results"]}
        assert [parent["uuid"] for parent in rows["Live"]["primaryParents"]] == [str(energy.pk)]
        assert rows["Energy"]["primaryParents"] == []
        assert live.parent_id == energy.pk
