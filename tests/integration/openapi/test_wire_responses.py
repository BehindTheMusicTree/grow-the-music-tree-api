import json
import os

from jsonschema import ValidationError

from tests.utils.AppTestCase import AppTestCase
from tests.utils.openapi import ROOT, assert_response_matches_schema, normalize_wire, wire_fixture
from tests.utils.song_graph import install_graph_from_legacy_links


class TestStrictWireResponses(AppTestCase):
    """Real responses must match openapi.yaml exactly: an emitted key the schema does not declare fails."""

    def setUp(self):
        super().setUp()
        factory = self.model_fixture_factory
        self.root = factory.create_genre("Root")
        self.child = factory.create_genre("Child", parent=self.root)
        self.grandchild = factory.create_genre("Grandchild", parent=self.child)
        self.other_root = factory.create_genre("Other root")
        self.child.secondary_parents.add(self.other_root)
        self.tag = factory.create_tag("Mood")
        self.bare_song = factory.create_song("Bare", self.child, youtube_video_id=None)
        self.album = factory.create_album("Album")
        self.playable = factory.create_song("Playable", self.child, album=self.album)
        self.unplayable = factory.create_song(
            "Gone", self.grandchild, youtube_video_id="abcdefghijk", youtube_unplayable_reason="private"
        )
        self.artist = factory.create_artist("Artist")
        self.member = factory.create_artist("Member")
        factory.create_artist_membership(self.artist, self.member)
        factory.create_artist_link(self.artist, "official", "https://example.com")

    def get(self, url, **params):
        response = self.api_client.get(url, params or None)
        assert response.status_code == 200, (url, response.content[:300])
        assert_response_matches_schema(response, url.split("?")[0], strict=True)
        return response

    def test_genre_reads(self):
        self.get("/v1/genres/")
        for genre in (self.root, self.child):
            self.get(f"/v1/genres/{genre.uuid}/")
            self.get(f"/v1/genres/{genre.uuid}/overview/")

    def test_tree_reads(self):
        genre_roots = self.get("/v1/genres/tree/", tree_name="global").json()
        assert len(genre_roots) >= 2
        assert self.get("/v1/tags/tree/", tree_name="global").json()

    def test_genre_playlist_reads(self):
        listing = self.get("/v1/genre-playlists/").json()
        results = listing["results"] if isinstance(listing, dict) else listing
        assert results
        self.get("/v1/genre-playlists/tree/", tree_name="global")
        for item in results:
            self.get(f"/v1/genre-playlists/{item['uuid']}/")
            self.get(f"/v1/genre-playlists/{item['uuid']}/tracks/")

    def test_song_and_artist_reads(self):
        for song in (self.bare_song, self.playable, self.unplayable):
            self.get(f"/v1/library/songs/{song.uuid}/")
            self.get(f"/v1/library/songs/{song.uuid}/history/")
        self.get(f"/v1/artists/{self.artist.uuid}/")
        self.get(f"/v1/artists/{self.artist.uuid}/genre-counts/")

    def test_strict_mode_rejects_an_undeclared_key(self):
        response = self.api_client.get(f"/v1/artists/{self.artist.uuid}/")
        original = response.json
        response.json = lambda: {**original(), "surprise": 1}
        with self.assertRaises(ValidationError):
            assert_response_matches_schema(response, "/v1/artists/x/", strict=True)

    def test_strict_mode_rejects_a_missing_required_key(self):
        response = self.api_client.get(f"/v1/artists/{self.artist.uuid}/")
        original = response.json()
        response.json = lambda: {key: value for key, value in original.items() if key != "name"}
        with self.assertRaises(ValidationError):
            assert_response_matches_schema(response, "/v1/artists/x/", strict=True)

    def write(self, method, url, data, expected):
        response = getattr(self.api_client, method)(url, data, format="json")
        assert response.status_code == expected, (url, response.content[:300])
        assert_response_matches_schema(response, url, method=method, strict=True)

    def test_writes(self):
        self.write("post", "/v1/genres/", {"name": "Fresh", "parent": str(self.root.uuid)}, 201)
        self.write(
            "put", f"/v1/genres/{self.grandchild.uuid}/", {"name": "Renamed", "parent": str(self.child.uuid)}, 200
        )
        self.write("post", "/v1/tags/", {"name": "Dark"}, 201)
        self.write("post", "/v1/manual-playlists/", {"name": "Mine"}, 201)


class TestWireFixtures(AppTestCase):
    """The committed fixtures the client contract test parses are real, normalized responses (REGENERATE_FIXTURES=1)."""

    def check(self, name, url):
        response = self.api_client.get(url)
        assert response.status_code == 200
        assert_response_matches_schema(response, url.split("?")[0], strict=True)
        data = normalize_wire(response.json())
        if os.environ.get("REGENERATE_FIXTURES"):
            (ROOT / "tests/fixtures/openapi" / f"{name}.json").write_text(json.dumps(data, indent=2) + "\n")
        assert data == wire_fixture(name)

    def test_genre_playlist_tree_fixture(self):
        root = self.model_fixture_factory.create_genre("Root")
        self.model_fixture_factory.create_genre("Child", parent=root)
        install_graph_from_legacy_links()
        self.check("genre-playlist-tree", "/v1/genre-playlists/tree/?tree_name=global")

    def test_song_without_album_or_video_fixture(self):
        genre = self.model_fixture_factory.create_genre("Root")
        song = self.model_fixture_factory.create_song("Bare", genre, youtube_video_id=None)
        self.check("song-without-album-or-video", f"/v1/library/songs/{song.uuid}/")
