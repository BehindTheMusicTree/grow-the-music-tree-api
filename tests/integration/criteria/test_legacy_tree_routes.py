from rest_framework import status

from tests.utils.AppTestCase import AppTestCase


class TestCase(AppTestCase):
    """The kit's lineage tree export and import answer 405: the reference graph replaced the lineage they read."""

    def test_tree_routes_then_405(self):
        for resource in ("genres", "tags"):
            with self.subTest(resource=resource):
                tree_import = self.api_client.post(f"/v1/{resource}/tree/import/")

                assert tree_import.status_code == status.HTTP_405_METHOD_NOT_ALLOWED

        assert self.api_client.get("/v1/tags/tree/").status_code == status.HTTP_405_METHOD_NOT_ALLOWED

    def test_genre_tree_serves_the_reference_graph(self):
        # GET genres/tree/ is the genre tree now; without a published reference graph it is a client error, not a 405.
        response = self.api_client.get("/v1/genres/tree/")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "graph" in response.json()["details"]["fieldErrors"]
