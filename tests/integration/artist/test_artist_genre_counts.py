from django.urls import reverse
from rest_framework import status

from grow.model.criteria.children.genre.Genre import Genre
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents, link_extra_parents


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

    def counts(self, artist=None) -> dict[str, int]:
        install_graph_from_parents()
        response = self.api_client.get(path=reverse("artist-genre-counts", kwargs={"pk": (artist or self.artist).uuid}))
        assert response.status_code == status.HTTP_200_OK
        names = {genre.pk: genre.name for genre in Genre.objects.filter(pk__in=[r["genre"] for r in response.data])}
        return {names[row["genre"]]: row["songs_count"] for row in response.data}

    def song(self, title, genre, **kwargs):
        return self.factory.create_song(title=title, genre=genre, artists=[self.artist], **kwargs)

    def test_subtree_folds_into_ascendants_only(self):
        self.song("Straight Edge", self.hardcore)
        self.song("Filler", self.punk)

        assert self.counts() == {"Hardcore": 1, "Punk": 2, "Rock": 2}

    def test_deep_leaf_only_artist_includes_ancestors(self):
        self.song("Straight Edge", self.hardcore)

        assert self.counts() == {"Hardcore": 1, "Punk": 1, "Rock": 1}

    def test_songs_count_includes_unplayable_songs(self):
        self.song("Playable", self.punk)
        self.song("No video", self.punk, youtube_video_id=None)
        self.song("Unplayable", self.punk, youtube_unplayable_reason="removed")

        assert self.counts() == {"Punk": 3, "Rock": 3}

    def test_genreless_songs_count_under_no_genre(self):
        self.song("Orphan", None)
        self.song("Orphan without video", None, youtube_video_id=None)

        response = self.api_client.get(path=reverse("artist-genre-counts", kwargs={"pk": self.artist.uuid}))

        assert [(r["genre"], r["songs_count"]) for r in response.data] == [(None, 2)]

    def test_other_artists_songs_are_ignored(self):
        other = self.factory.create_artist("Other")
        self.factory.create_song(title="Bebop", genre=self.jazz, artists=[other])
        self.song("Straight Edge", self.hardcore)

        assert set(self.counts()) == {"Hardcore", "Punk", "Rock"}
        assert self.counts(other) == {"Jazz": 1}

    def test_artist_without_songs_then_empty(self):
        assert self.counts() == {}

    def test_unknown_artist_then_404(self):
        response = self.api_client.get(
            path=reverse("artist-genre-counts", kwargs={"pk": "0c4b2a83-6a5c-4c1d-9f43-3b9d8f0b2e11"})
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_malformed_uuid_then_404(self):
        response = self.api_client.get("/v1/artists/not-a-uuid/genre-counts/")

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_artist_counts_include_regional_descendants_in_the_scoped_catalogue(self):
        regional = self.factory.create_genre("Regional", tree_name="regional")
        link_extra_parents(regional, self.rock)
        self.song("Regional song", regional)

        install_graph_from_parents()
        response = self.api_client.get(path=reverse("artist-genre-counts", kwargs={"pk": self.artist.uuid}))

        assert response.status_code == status.HTTP_200_OK
        row = next(row for row in response.json() if row["genre"] == str(self.rock.uuid))
        assert row["songsCount"] == 0
        assert row["catalogue"]["genreAndSubgenresTracksCount"] == {"global": 0, "regional": 1, "all": 1}
