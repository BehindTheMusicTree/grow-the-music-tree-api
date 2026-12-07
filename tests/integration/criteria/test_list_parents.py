from django.urls import reverse
from rest_framework import status

from tests.integration.criteria.GenreTestCase import GenreTestCase
from tests.utils.song_graph import install_song_graph


class TestCase(GenreTestCase):
    def test_list_primary_parents_are_the_graph_parents(self):
        france = self.model_fixture_factory.create_genre("France")
        occitan = self.model_fixture_factory.create_genre("Occitan folk", parent=france)
        overview = self.model_fixture_factory.create_genre("Gascony", parent=france)
        folk = self.model_fixture_factory.create_genre("Gascon folk", parent=occitan)
        install_song_graph(
            {france: [], occitan: [], overview: [], folk: []},
            classifications=[(occitan, france), (overview, france), (folk, occitan), (folk, overview)],
        )
        # Stale legacy links: neither a primary nor a secondary parent in the graph.
        stale = self.model_fixture_factory.create_genre("Stale")
        folk.additional_primary_parents.add(stale)
        folk.secondary_parents.add(france)

        response = self.api_client.get(reverse("genre-list"), {"page_size": 100})

        assert response.status_code == status.HTTP_200_OK
        rows = {row["name"]: row for row in response.json()["results"]}
        assert sorted(parent["name"] for parent in rows["Gascon folk"]["primaryParents"]) == [
            "Gascony",
            "Occitan folk",
        ]
        assert rows["France"]["primaryParents"] == []
        assert all("secondaryParents" not in row for row in rows.values())
