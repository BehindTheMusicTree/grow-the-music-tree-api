import gzip
import hashlib
import json

from django.core.cache import cache
from django.urls import reverse
from rest_framework import status

from grow.model.artist.Artist import Artist
from grow.model.region_map.RegionMapFile import RegionMapFile
from grow.model.region_map.RegionMapSnapshot import RegionMapSnapshot
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents


def _snapshot(*region_ids: str) -> RegionMapSnapshot:
    return _stored({"regions": [{"id": region_id} for region_id in region_ids]})


def _stored(index: dict) -> RegionMapSnapshot:
    body = json.dumps(index).encode()
    sha256 = hashlib.sha256(body).hexdigest()
    compressed = gzip.compress(body)
    RegionMapFile.objects.get_or_create(sha256=sha256, defaults={"body": compressed, "size": len(compressed)})
    RegionMapSnapshot.objects.all().delete()
    return RegionMapSnapshot.objects.create(checksum=sha256)


class TestCase(AppTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        factory = self.model_fixture_factory
        self.band = factory.create_artist("Pink Floyd", type=Artist.Type.GROUP, country="GB", begin_year=1965)
        self.waters = factory.create_artist("Roger Waters", type=Artist.Type.PERSON)
        factory.create_artist_membership(self.band, self.waters, begin_year=1965, end_year=1985, roles=["bass guitar"])
        factory.create_artist_link(self.band, "wikidata", "https://www.wikidata.org/wiki/Q2306")
        album = factory.create_album("The Wall", year="1979", primary_type="Album")
        album.album_artists.set([self.band])
        factory.create_song(title="Comfortably Numb", genre=factory.create_genre("Rock"), artists=[self.band])
        install_graph_from_parents()
        self.api_client.credentials()

    def test_anonymous_list_then_simple_shape(self):
        response = self.api_client.get(path=reverse("artist-list"), data={"name": "pink"})

        assert response.status_code == status.HTTP_200_OK
        (artist,) = response.data["results"]
        assert (artist["name"], artist["tracks_count"], artist["albums"][0]["name"]) == ("Pink Floyd", 1, "The Wall")
        assert "tracks" not in artist

    def test_invalid_page_size_then_400(self):
        for value in ("0", "-1", "abc"):
            response = self.api_client.get(path=reverse("artist-list"), data={"page_size": value})

            assert response.status_code == status.HTTP_400_BAD_REQUEST, value

    def test_page_size_above_max_then_capped(self):
        response = self.api_client.get(path=reverse("artist-list"), data={"page_size": "1000"})

        assert response.status_code == status.HTTP_200_OK
        assert response.data["pageSize"] == 100

    def test_anonymous_detail_then_artist_page_shape(self):
        response = self.api_client.get(path=reverse("artist-detail", kwargs={"pk": self.band.uuid}))

        assert response.status_code == status.HTTP_200_OK
        assert (response.data["type"], response.data["country"], response.data["tracks_count"]) == ("group", "GB", 1)
        assert response.data["members"][0]["artist"]["name"] == "Roger Waters"
        assert response.data["links"] == [{"kind": "wikidata", "url": "https://www.wikidata.org/wiki/Q2306"}]
        assert response.data["albums"][0]["primary_type"] == "Album"

    def _set_origin(self) -> str:
        Artist.objects.filter(pk=self.band.pk).update(
            origin_name="Liverpool",
            origin_kind="city",
            origin_source="begin_area",
            origin_wikidata_id="Q24826",
            origin_longitude=-2.99,
            origin_latitude=53.41,
            origin_region_id="Q23",
        )
        return reverse("artist-detail", kwargs={"pk": self.band.uuid})

    def test_detail_then_origin_null_until_set(self):
        url = reverse("artist-detail", kwargs={"pk": self.band.uuid})

        assert self.api_client.get(path=url).data["origin"] is None

        _snapshot("Q23")
        self._set_origin()

        assert self.api_client.get(path=url).data["origin"] == {
            "name": "Liverpool",
            "kind": "city",
            "source": "begin_area",
            "wikidata_id": "Q24826",
            "longitude": -2.99,
            "latitude": 53.41,
            "region_id": "Q23",
        }

    def test_detail_then_origin_region_null_without_snapshot(self):
        url = self._set_origin()

        origin = self.api_client.get(path=url).data["origin"]

        assert (origin["name"], origin["region_id"]) == ("Liverpool", None)

    def test_detail_then_origin_region_null_when_not_drawn(self):
        url = self._set_origin()
        _snapshot("Q1")

        assert self.api_client.get(path=url).data["origin"]["region_id"] is None

    def test_detail_then_origin_region_is_drawn_only_when_the_dated_node_has_a_drawing(self):
        url = self._set_origin()
        _stored({"schemaVersion": 2, "regions": [{"id": "Q23", "drawingId": "drawing-Q23"}]})
        assert self.api_client.get(path=url).data["origin"]["region_id"] == "Q23"

        _stored({"schemaVersion": 2, "regions": [{"id": "Q23", "drawingId": None}]})

        assert self.api_client.get(path=url).data["origin"]["region_id"] is None

    def test_detail_then_origin_region_follows_the_latest_snapshot(self):
        url = self._set_origin()
        _snapshot("Q1")
        assert self.api_client.get(path=url).data["origin"]["region_id"] is None

        _snapshot("Q1", "Q23")

        assert self.api_client.get(path=url).data["origin"]["region_id"] == "Q23"

    def _set_places(self) -> str:
        factory = self.model_fixture_factory
        liverpool = {"name": "Liverpool", "kind": "city", "wikidata_id": "Q24826", "region_id": "Q23"}
        point = {"longitude": -2.99, "latitude": 53.41}
        factory.create_artist_place(
            self.band,
            "musicbrainz",
            "birth",
            musicbrainz_area_id="7a1b1b43-2d8e-4e0a-8b8a-5b3a3e0f6c11",
            **liverpool,
            **point,
        )
        factory.create_artist_place(self.band, "wikidata", "work", wikidata_id="Q84")
        factory.create_artist_place(self.band, "wikidata", "birth", **liverpool, **point)
        factory.create_artist_place(
            self.band,
            "musicbrainz",
            "base",
            musicbrainz_area_id="9d5dd675-3cf4-4296-9e39-67865ebee758",
            name="England",
            kind="country",
            wikidata_id="Q21",
            region_id="Q21",
        )
        return reverse("artist-detail", kwargs={"pk": self.band.uuid})

    def test_detail_then_places_of_both_sources_in_order_with_drawn_regions(self):
        _snapshot("Q23")
        url = self._set_places()
        liverpool = {
            "name": "Liverpool",
            "kind": "city",
            "wikidata_id": "Q24826",
            "longitude": -2.99,
            "latitude": 53.41,
            "region_id": "Q23",
        }
        unplaced = {"longitude": None, "latitude": None, "region_id": None}

        assert self.api_client.get(path=url).data["places"] == [
            {
                "relationship": "base",
                "source": "musicbrainz",
                "name": "England",
                "kind": "country",
                "wikidata_id": "Q21",
                **unplaced,
            },
            {"relationship": "birth", "source": "musicbrainz", **liverpool},
            {"relationship": "birth", "source": "wikidata", **liverpool},
            {
                "relationship": "work",
                "source": "wikidata",
                "name": None,
                "kind": None,
                "wikidata_id": "Q84",
                **unplaced,
            },
        ]

    def test_detail_then_no_places_is_an_empty_list(self):
        url = reverse("artist-detail", kwargs={"pk": self.band.uuid})

        assert self.api_client.get(path=url).data["places"] == []

    def test_detail_then_place_regions_null_without_snapshot(self):
        url = self._set_places()

        places = self.api_client.get(path=url).data["places"]

        assert [place["region_id"] for place in places] == [None] * 4

    def test_detail_then_playable_tracks_count_excludes_unplayable_songs(self):
        factory = self.model_fixture_factory
        prog = factory.create_genre("Prog")
        factory.create_song(title="No Video", genre=prog, artists=[self.band], youtube_video_id=None)
        factory.create_song(
            title="Blocked", genre=prog, artists=[self.band], youtube_unplayable_reason="embedding_disabled"
        )
        install_graph_from_parents()

        response = self.api_client.get(path=reverse("artist-detail", kwargs={"pk": self.band.uuid}))

        assert (response.data["tracks_count"], response.data["playable_tracks_count"]) == (3, 1)

    def test_detail_then_counts_match_the_song_list_with_genreless_songs(self):
        factory = self.model_fixture_factory
        factory.create_song(title="Genreless", genre=None, artists=[self.band])
        factory.create_song(title="Genreless No Video", genre=None, artists=[self.band], youtube_video_id=None)
        install_graph_from_parents()

        self._assert_counts_match_song_list(self.band, (3, 2))

    def test_detail_then_counts_an_artist_with_only_genreless_songs(self):
        factory = self.model_fixture_factory
        artist = factory.create_artist("Terror/Cactus")
        factory.create_song(title="Upland Sandpiper", genre=None, artists=[artist])
        install_graph_from_parents()

        self._assert_counts_match_song_list(artist, (1, 1))

    def _assert_counts_match_song_list(self, artist, expected):
        detail = self.api_client.get(path=reverse("artist-detail", kwargs={"pk": artist.uuid})).data
        totals = tuple(
            self.api_client.get(path=reverse("song-list"), data={"artist": str(artist.uuid), "page": 1, **params}).data[
                "overallTotal"
            ]
            for params in ({}, {"playable": "true"})
        )

        assert (detail["tracks_count"], detail["playable_tracks_count"]) == totals == expected

    def test_unknown_artist_then_404(self):
        response = self.api_client.get(
            path=reverse("artist-detail", kwargs={"pk": "0c4b2a83-6a5c-4c1d-9f43-3b9d8f0b2e11"})
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
