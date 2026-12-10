from io import StringIO

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.urls import reverse
from rest_framework import status
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_genre_kit.criteria.playlist.bootstrap_criterialess_playlists_for_user import (
    bootstrap_criterialess_playlists_for_user,
)
from the_music_tree_genre_kit.criteria.playlist.CriterialessPlaylistNames import CriterialessPlaylistNames

from grow.genre_music.catalogue_verification import verify_catalogue_counts
from grow.model.artist.Artist import Artist
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.playlist.children.criteria.CriteriaPlaylist import CriteriaPlaylist
from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from grow.model.playlist.GenreCatalogueCount import GenreCatalogueCount
from grow.model.song.Song import Song
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents, move_song_genre

TREE_PATH = reverse("genre-playlist-list") + "tree/"


class TestCase(AppTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.factory = self.model_fixture_factory
        self.rock = self.factory.create_genre("Rock")
        self.punk = self.factory.create_genre("Punk", parent=self.rock)
        self.jazz = self.factory.create_genre("Jazz")

    def stored(self) -> dict[str, int]:
        counts = dict(GenreCatalogueCount.objects.values_list("genre_id", "tracks_count"))
        return {
            name or CriterialessPlaylistNames.GENRE: counts.get(genre, 0)
            for name, genre in GenrePlaylist.objects.filter(user__isnull=True).values_list(
                "criteria___name", "criteria_id"
            )
        }

    def assert_exact(self):
        assert all(report.valid for report in verify_catalogue_counts().values())

    def tree_songs_counts(self) -> dict[str, tuple[int, int]]:
        install_graph_from_parents()
        response = self.api_client.get(TREE_PATH, {"tree_name": "global"})
        assert response.status_code == status.HTTP_200_OK
        return {row["name"]: (row["songsCount"], row["tracksCount"]) for row in response.json()}

    def test_readers_use_the_catalogue_projection(self):
        install_graph_from_parents()
        self.factory.create_song(title="Punk song", genre=self.punk)
        self.factory.create_song(title="Genreless song", genre=None)

        counts = self.tree_songs_counts()

        assert counts["Punk"] == (1, 1)
        assert counts["Rock"] == (1, 1)
        assert counts["Jazz"] == (0, 0)
        assert counts[CriterialessPlaylistNames.GENRE][0] == 1

    def test_tree_folds_playable_and_unplayable_songs_into_ascendants(self):
        install_graph_from_parents()
        self.factory.create_song(title="Playable", genre=self.punk)
        self.factory.create_song(title="No video", genre=self.punk, youtube_video_id=None)
        self.factory.create_song(title="Removed", genre=self.rock, youtube_unplayable_reason="removed")

        counts = self.tree_songs_counts()

        assert counts["Punk"] == (2, 1)
        assert counts["Rock"] == (3, 1)
        assert counts["Jazz"] == (0, 0)
        rows = {row["name"]: row["catalogue"] for row in self.api_client.get(TREE_PATH, {"tree_name": "global"}).json()}
        assert rows["Rock"] == {
            "genreOnlyTracksCount": 1,
            "genreAndSubgenresTracksCount": {"global": 3, "regional": 1, "all": 3},
        }
        assert rows["Punk"] == {
            "genreOnlyTracksCount": 2,
            "genreAndSubgenresTracksCount": {"global": 2, "regional": 2, "all": 2},
        }
        assert rows["Jazz"] == {
            "genreOnlyTracksCount": 0,
            "genreAndSubgenresTracksCount": {"global": 0, "regional": 0, "all": 0},
        }
        self.assert_exact()

    def test_genreless_songs_count_on_the_genreless_playlist(self):
        self.factory.create_song(title="Nameless", genre=None)

        assert self.tree_songs_counts()[CriterialessPlaylistNames.GENRE][0] == 1
        self.assert_exact()

    def test_reparenting_moves_the_subtree_count(self):
        self.factory.create_song(title="Punk song", genre=self.punk)

        Genre.objects.update_instance(self.punk, parent=self.jazz)

        assert self.tree_songs_counts()["Rock"][0] == 0
        assert self.tree_songs_counts()["Jazz"][0] == 1
        self.assert_exact()

    def test_count_change_bumps_the_tree_etag(self):
        etag = self.api_client.get(TREE_PATH, {"tree_name": "global"})["ETag"]

        self.factory.create_song(title="Song", genre=self.jazz)

        assert self.api_client.get(TREE_PATH, {"tree_name": "global"}, HTTP_IF_NONE_MATCH=etag).status_code == 200

    def test_other_owner_songs_are_not_counted(self):
        other_user = User.objects.create(username="other-user")
        bootstrap_criterialess_playlists_for_user(user=other_user, criteria_playlist_model=CriteriaPlaylist)
        self.factory.create_song(title="Private", genre=self.jazz, user=other_user)

        assert self.stored()["Jazz"] == 0

    def test_create_assign_genre_and_delete_keep_counts_exact(self):
        song = self.factory.create_song(title="Song", genre=self.punk)
        install_graph_from_parents()
        assert self.stored()["Punk"] == 1
        self.assert_exact()

        move_song_genre(song, self.jazz)
        assert (self.stored()["Punk"], self.stored()["Jazz"]) == (0, 1)
        self.assert_exact()

        move_song_genre(song, None)
        assert self.stored()[CriterialessPlaylistNames.GENRE] == 1
        self.assert_exact()

        Song.objects.delete_instance(song)
        assert self.stored()[CriterialessPlaylistNames.GENRE] == 0
        self.assert_exact()

    def test_unplayable_song_counts_and_playability_change_leaves_count_alone(self):
        song = self.factory.create_song(title="Song", genre=self.jazz, youtube_video_id=None)
        install_graph_from_parents()
        assert self.stored()["Jazz"] == 1

        Song.objects.update_instance(song, youtube_video_id="dQw4w9WgXcQ")

        assert self.stored()["Jazz"] == 1
        self.assert_exact()

    def test_album_delete_decrements_its_songs(self):
        album = self.factory.create_album("Album")
        self.factory.create_song(title="One", genre=self.punk, album=album)
        self.factory.create_song(title="Two", genre=self.jazz, album=album)

        type(album).objects.delete_instance(album)

        assert self.stored()["Punk"] == self.stored()["Jazz"] == 0
        self.assert_exact()

    def test_artist_delete_decrements_its_songs(self):
        artist = self.factory.create_artist("Band")
        self.factory.create_song(title="One", genre=self.punk, artists=[artist])

        Artist.objects.delete_instance(artist)

        assert self.stored()["Punk"] == 0
        self.assert_exact()

    def test_graph_bound_genre_with_songs_cannot_be_deleted(self):
        self.factory.create_song(title="Punk song", genre=self.punk)
        install_graph_from_parents()

        with self.assertRaisesRegex(AppValidationException, "bound to the reference graph"):
            Genre.objects.delete_instance(self.punk)

        assert self.stored()["Punk"] == 1
        self.assert_exact()

        # The manager refuses before any write; the 0132 trigger still guards a raw delete.
        with self.assertRaisesRegex(IntegrityError, "Permanent graph genre cannot be deleted"), transaction.atomic():
            Genre.objects.filter(pk=self.punk.pk).delete()

    def test_root_genre_delete_moves_its_songs_to_genreless(self):
        self.factory.create_song(title="Jazz song", genre=self.jazz)

        Genre.objects.delete_instance(self.jazz)

        assert self.stored()[CriterialessPlaylistNames.GENRE] == 1
        self.assert_exact()

    def test_recount_command_repairs_a_drifted_count(self):
        self.factory.create_song(title="Punk song", genre=self.punk)
        install_graph_from_parents()
        GenreCatalogueCount.objects.filter(genre_id=self.punk.pk).update(tracks_count=0)
        call_command("verify_genre_catalogue_counts", repair=True, stdout=StringIO())
        assert self.stored()["Punk"] == 1
