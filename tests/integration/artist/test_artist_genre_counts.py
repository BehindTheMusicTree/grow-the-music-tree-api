from django.contrib.auth.models import User
from django.core.cache import cache
from django.urls import reverse
from rest_framework import status
from the_music_tree_genre_kit.criteria.playlist.CriterialessPlaylistNames import CriterialessPlaylistNames
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel

from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents, install_song_graph, link_extra_parents


class TestCase(AppTestCase):
    def setUp(self):
        super().setUp()
        self.factory = self.model_fixture_factory
        self.api_client.credentials()
        self.rock = self.factory.create_genre("Rock")
        self.punk = self.factory.create_genre("Punk", parent=self.rock)
        self.hardcore = self.factory.create_genre("Hardcore", parent=self.punk)
        self.jazz = self.factory.create_genre("Jazz")
        self.artist = self.factory.create_artist("Minor Threat")
        install_graph_from_parents()

    def counts(self, artist=None) -> dict[str, tuple[int, int]]:
        install_graph_from_parents()
        response = self.api_client.get(path=reverse("artist-genre-counts", kwargs={"pk": (artist or self.artist).uuid}))
        assert response.status_code == status.HTTP_200_OK
        names = {
            str(pk): name
            for pk, name in GenrePlaylist.objects.filter(
                uuid__in=[row["genre_playlist"] for row in response.data]
            ).values_list("uuid", "criteria___name")
        }
        return {names[str(row["genre_playlist"])]: (row["songs_count"], row["tracks_count"]) for row in response.data}

    def song(self, title, genre, **kwargs):
        return self.factory.create_song(title=title, genre=genre, artists=[self.artist], **kwargs)

    def test_subtree_folds_into_ascendants_only(self):
        self.song("Straight Edge", self.hardcore)
        self.song("Filler", self.punk)

        assert self.counts() == {"Hardcore": (1, 1), "Punk": (2, 2), "Rock": (2, 2)}

    def test_deep_leaf_only_artist_includes_ancestors(self):
        self.song("Straight Edge", self.hardcore)

        assert self.counts() == {"Hardcore": (1, 1), "Punk": (1, 1), "Rock": (1, 1)}

    def test_songs_count_includes_unplayable_but_tracks_count_does_not(self):
        self.song("Playable", self.punk)
        self.song("No video", self.punk, youtube_video_id=None)
        self.song("Unplayable", self.punk, youtube_unplayable_reason="removed")

        assert self.counts() == {"Punk": (3, 1), "Rock": (3, 1)}

    def test_genreless_songs_count_toward_genreless_playlist(self):
        self.song("Orphan", None)
        self.song("Orphan without video", None, youtube_video_id=None)

        playlist = GenrePlaylist.objects.get(criteria__isnull=True, user__isnull=True)
        response = self.api_client.get(path=reverse("artist-genre-counts", kwargs={"pk": self.artist.uuid}))

        assert playlist.name == CriterialessPlaylistNames.GENRE
        assert [(str(r["genre_playlist"]), r["songs_count"], r["tracks_count"]) for r in response.data] == [
            (str(playlist.uuid), 2, 1)
        ]

    def test_other_artists_songs_are_ignored(self):
        other = self.factory.create_artist("Other")
        self.factory.create_song(title="Bebop", genre=self.jazz, artists=[other])
        self.song("Straight Edge", self.hardcore)

        assert set(self.counts()) == {"Hardcore", "Punk", "Rock"}
        assert self.counts(other) == {"Jazz": (1, 1)}

    def test_artist_without_songs_then_empty(self):
        assert self.counts() == {}

    def test_unknown_artist_then_404(self):
        response = self.api_client.get(
            path=reverse("artist-genre-counts", kwargs={"pk": "0c4b2a83-6a5c-4c1d-9f43-3b9d8f0b2e11"})
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_only_canonical_rows_count(self):
        user = User.objects.create(username="other-user")
        private_genre = self.factory.create_genre("Private", user=user)
        self.factory.create_song(title="Mine", genre=private_genre, artists=[self.artist], user=user)
        self.song("Straight Edge", self.hardcore)

        assert set(self.counts()) == {"Hardcore", "Punk", "Rock"}

    def test_malformed_uuid_then_404(self):
        response = self.api_client.get("/v1/artists/not-a-uuid/genre-counts/")

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_artist_tree_uses_membership_and_catalogue_counts(self):
        cache.clear()
        playable = self.song("Playable", self.punk)
        self.song("Unavailable", self.punk, youtube_video_id=None)
        playlist = GenrePlaylist.objects.get(criteria=self.punk)
        install_graph_from_parents()
        # After the install: its genre playlist sync re-creates the membership this test removes.
        TrackPlaylistRel.objects.filter(track=playable, playlist=playlist).delete()
        path = reverse("genre-playlist-list") + "tree/"
        response = self.api_client.get(path, {"tree_name": "global", "artist": str(self.artist.uuid)})

        assert response.status_code == 200
        rows = {row["name"]: row for row in response.json()}
        assert set(rows) == {"Rock", "Punk"}
        assert rows["Punk"]["catalogue"] == {
            "genreOnlyTracksCount": 2,
            "genreAndSubgenresTracksCount": {"global": 2, "regional": 2, "all": 2},
        }
        assert rows["Punk"]["genreOnlyTracksCount"] == 0
        assert rows["Punk"]["genreAndSubgenresTracksCount"] == {"global": 0, "regional": 0, "all": 0}
        assert rows["Rock"]["genreOnlyTracksCount"] == 0
        assert rows["Rock"]["genreAndSubgenresTracksCount"] == {"global": 1, "regional": 0, "all": 1}
        assert "viewsCount" not in rows["Rock"]
        assert response["Cache-Control"] == "no-store"
        assert self.api_client.get(path, {"tree_name": "global", "artist": "bad"}).status_code == 400
        assert (
            self.api_client.get(
                path, {"tree_name": "global", "artist": "0c4b2a83-6a5c-4c1d-9f43-3b9d8f0b2e11"}
            ).status_code
            == 404
        )

    def test_artist_tree_scope_counts_use_actual_parent_memberships(self):
        regional = self.factory.create_genre("Regional", tree_name="regional")
        link_extra_parents(regional, self.rock)
        install_graph_from_parents()
        self.song("Direct", self.rock)
        self.song("Canonical", self.punk)
        regional_song = self.song("Regional song", regional)
        playlist = GenrePlaylist.objects.get(criteria=self.rock)
        TrackPlaylistRel.objects.get_or_create(playlist=playlist, track=regional_song, defaults={"user": None})
        install_graph_from_parents()
        path = reverse("genre-playlist-list") + "tree/"
        response = self.api_client.get(path, {"tree_name": "global", "artist": str(self.artist.uuid)})
        assert response.status_code == 200
        row = next(row for row in response.json() if row["name"] == "Rock")
        expected = {"global": 2, "regional": 2, "all": 3}
        assert row["catalogue"]["genreAndSubgenresTracksCount"] == expected
        assert row["genreAndSubgenresTracksCount"] == expected
        TrackPlaylistRel.objects.filter(playlist=playlist, track=regional_song).delete()
        response = self.api_client.get(path, {"tree_name": "global", "artist": str(self.artist.uuid)})
        row = next(row for row in response.json() if row["name"] == "Rock")
        assert row["catalogue"]["genreAndSubgenresTracksCount"] == expected
        assert row["genreAndSubgenresTracksCount"] == {"global": 2, "regional": 1, "all": 2}

    def test_artist_counts_use_actual_membership_and_scoped_catalogue(self):
        regional = self.factory.create_genre("Regional", tree_name="regional")
        link_extra_parents(regional, self.rock)
        song = self.song("Regional song", regional)
        playlist = GenrePlaylist.objects.get(criteria=self.rock)
        TrackPlaylistRel.objects.get_or_create(playlist=playlist, track=song, defaults={"user": None})

        install_graph_from_parents()
        path = reverse("artist-genre-counts", kwargs={"pk": self.artist.uuid})
        response = self.api_client.get(path)
        assert response.status_code == 200
        row = next(row for row in response.json() if row["genrePlaylist"] == str(playlist.uuid))
        assert row["songsCount"] == 0
        assert row["tracksCount"] == 0
        assert row["catalogue"]["genreAndSubgenresTracksCount"] == {"global": 0, "regional": 1, "all": 1}
        assert row["genreAndSubgenresTracksCount"] == {"global": 0, "regional": 1, "all": 1}

        TrackPlaylistRel.objects.filter(playlist=playlist, track=song).delete()
        response = self.api_client.get(path)
        row = next(row for row in response.json() if row["genrePlaylist"] == str(playlist.uuid))
        assert row["genreAndSubgenresTracksCount"] == {"global": 0, "regional": 0, "all": 0}

    def test_artist_tree_keeps_canonical_genre_with_only_regional_songs(self):
        regional = self.factory.create_genre("Regional", tree_name="regional")
        link_extra_parents(regional, self.rock)
        self.song("Regional song", regional)

        install_graph_from_parents()
        path = reverse("genre-playlist-list") + "tree/"
        response = self.api_client.get(path, {"tree_name": "global", "artist": str(self.artist.uuid)})

        assert response.status_code == 200
        row = next(row for row in response.json() if row["name"] == "Rock")
        assert row["songsCount"] == 0
        assert row["catalogue"]["genreAndSubgenresTracksCount"] == {"global": 0, "regional": 1, "all": 1}

    def test_artist_tree_keeps_two_classification_parents_of_a_genre(self):
        song = self.song("Song", self.punk)
        genres = {self.rock: [], self.punk: [song], self.hardcore: [], self.jazz: []}
        # A display parent must be a transmitting parent of the import, so the rock link is a classification too.
        install_song_graph(genres, classifications=[(self.punk, self.jazz), (self.punk, self.rock)])

        path = reverse("genre-playlist-list") + "tree/"
        response = self.api_client.get(path, {"tree_name": "global", "artist": str(self.artist.uuid)})

        rows = response.json()
        assert {row["name"] for row in rows} == {"Rock", "Punk", "Jazz"}
        assert {row["parent"]["uuid"] for row in rows if row["parent"]} <= {row["uuid"] for row in rows}

    def test_regional_artist_tree_with_a_global_display_parent_then_row_is_top_level(self):
        regional = self.factory.create_genre("French punk", parent=self.punk, tree_name="regional")
        self.song("Song", regional)
        install_graph_from_parents()

        path = reverse("genre-playlist-list") + "tree/"
        response = self.api_client.get(path, {"tree_name": "regional", "artist": str(self.artist.uuid)})

        assert response.status_code == 200
        assert "French punk" in {row["name"] for row in response.json()}

    def test_artist_tree_does_not_reuse_a_global_etag_or_artist_results(self):
        path = reverse("genre-playlist-list") + "tree/"
        self.song("Song", self.punk)
        install_graph_from_parents()
        other = self.factory.create_artist("Other")
        global_response = self.api_client.get(path, {"tree_name": "global"})
        filtered = self.api_client.get(
            path,
            {"tree_name": "global", "artist": str(other.uuid)},
            HTTP_IF_NONE_MATCH=global_response["ETag"],
        )
        assert filtered.status_code == 200
        assert filtered.json() == []
        own = self.api_client.get(path, {"tree_name": "global", "artist": str(self.artist.uuid)})
        assert {row["name"] for row in own.json()} == {"Rock", "Punk"}
