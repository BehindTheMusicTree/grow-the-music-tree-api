from rest_framework import status

from tests.utils.AppTestCase import AppTestCase


class TestCase(AppTestCase):
    """The kit's lineage tree export and import are gone: the reference graph replaced them, so their routes answer 404."""

    def test_tree_routes_then_404(self):
        for resource in ("genres", "tags"):
            with self.subTest(resource=resource):
                tree_import = self.api_client.post(f"/v1/{resource}/tree/import/")

                assert tree_import.status_code == status.HTTP_404_NOT_FOUND

        assert self.api_client.get("/v1/tags/tree/").status_code == status.HTTP_404_NOT_FOUND
        assert self.api_client.get("/v1/tags/tree.json").status_code == status.HTTP_404_NOT_FOUND

    def test_genre_tree_serves_the_reference_graph(self):
        # GET genres/tree/ is the genre tree now; without a published reference graph it is a client error, not a 404.
        response = self.api_client.get("/v1/genres/tree/")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "graph" in response.json()["details"]["fieldErrors"]
