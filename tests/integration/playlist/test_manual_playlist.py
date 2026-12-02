from rest_framework import status

from grow.model.playlist.children.manual.ManualPlaylist import ManualPlaylist
from tests.utils.AppTestCase import AppTestCase
from tests.utils.openapi import assert_response_matches_schema

URL = "/v1/manual-playlists/"


class TestCase(AppTestCase):
    def create(self, name):
        return self.api_client.post(URL, {"name": name}, format="json")

    def test_admin_creates_a_canonical_playlist(self):
        response = self.create("Mine")

        assert response.status_code == status.HTTP_201_CREATED, response.content[:300]
        assert_response_matches_schema(response, URL, method="post", strict=True)
        assert ManualPlaylist.objects.get(uuid=response.json()["uuid"]).user is None

    def test_duplicate_name_is_rejected(self):
        self.create("Mix")

        response = self.create("Mix")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json()["details"]["fieldErrors"]["name"][0]["code"] == "name_duplicate"

    def test_name_prefixing_an_existing_one_is_accepted(self):
        self.create("Mix")

        assert self.create("Mi").status_code == status.HTTP_201_CREATED

    def test_list_filters_by_name_and_detail_reads(self):
        uuid = self.create("Mix").json()["uuid"]
        self.create("Other")

        listing = self.api_client.get(URL, {"name": "mi"})

        assert listing.status_code == status.HTTP_200_OK
        body = listing.json()
        results = body["results"] if isinstance(body, dict) else body
        assert [item["uuid"] for item in results] == [uuid]
        assert self.api_client.get(f"{URL}{uuid}/").status_code == status.HTTP_200_OK
