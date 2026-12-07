from rest_framework import status

from tests.utils.AppTestCase import AppTestCase


class TestCase(AppTestCase):
    """The kit's lineage tree export and import answer 405: the reference graph replaced the lineage they read."""

    def test_tree_routes_then_405(self):
        for resource in ("genres", "tags"):
            with self.subTest(resource=resource):
                tree = self.api_client.get(f"/v1/{resource}/tree/")
                tree_import = self.api_client.post(f"/v1/{resource}/tree/import/")

                assert tree.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
                assert tree_import.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
