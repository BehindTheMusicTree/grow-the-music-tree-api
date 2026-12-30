import base64
import json
from uuid import uuid4

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status

from grow.artist_song.rebuild import rebuild_artist_song
from grow.model.artist_song.ArtistSong import ArtistSong
from grow.model.artist_song.ArtistSongState import ArtistSongState
from grow.model.song.Song import Song
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_song_graph


class TestCase(AppTestCase):
    list_endpoint = "song-list"

    def _artist_with_songs(self, rows):
        """rows: (title, album_year). Triggers create the projection rows; the test sets their year directly."""
        genre = self.model_fixture_factory.create_genre("Rock")
        self.genre = genre
        artist = self.model_fixture_factory.create_artist("Handel")
        songs = []
        for title, year in rows:
            song = self.model_fixture_factory.create_song(title=title, genre=genre)
            song.artists.add(artist)
            ArtistSong.objects.update_or_create(artist=artist, song=song, defaults={"title": title, "album_year": year})
            songs.append(song)
        install_song_graph({genre: songs})
        return artist, songs

    def _walk(self, artist, ordering, size=2):
        response = self.api_client.get(
            path=reverse(self.list_endpoint), data={"artist": str(artist.uuid), "ordering": ordering, "pageSize": size}
        )
        seen = []
        while True:
            assert response.status_code == status.HTTP_200_OK, response.content
            assert response.data["overallTotal"] is None
            seen += [r["title"] for r in response.data["results"]]
            if response.data["next"] is None:
                return seen
            response = self.api_client.get(response.data["next"])

    def test_not_ready_is_503(self):
        artist, _ = self._artist_with_songs([("A", 2000)])

        response = self.api_client.get(path=reverse(self.list_endpoint), data={"artist": str(artist.uuid)})

        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE

    def test_title_cursor_walks_every_song_once_in_order(self):
        artist, _ = self._artist_with_songs([(t, 2000) for t in ("d", "a", "c", "b", "e")])
        ArtistSongState.objects.update_or_create(pk=1, defaults={"ready": True})

        assert self._walk(artist, "title") == ["a", "b", "c", "d", "e"]

    def test_title_cursor_keeps_tied_titles(self):
        artist, _ = self._artist_with_songs([("same", None)] * 5)
        ArtistSongState.objects.update_or_create(pk=1, defaults={"ready": True})

        assert self._walk(artist, "title") == ["same"] * 5

    def test_year_cursor_orders_descending_with_undated_last(self):
        artist, _ = self._artist_with_songs(
            [("n1", None), ("y1990", 1990), ("y2010", 2010), ("n2", None), ("y1990b", 1990), ("y2000", 2000)]
        )
        ArtistSongState.objects.update_or_create(pk=1, defaults={"ready": True})

        seen = self._walk(artist, "-albumYear", size=2)

        assert len(seen) == 6
        assert seen[0] == "y2010"
        assert seen[1] == "y2000"
        assert set(seen[2:4]) == {"y1990", "y1990b"}
        assert set(seen[4:]) == {"n1", "n2"}

    def test_from_pages_stay_on_the_artist_index(self):
        rows = [("d", 2000), ("a", None), ("c", 2010), ("b", 2000), ("e", None)]
        artist, songs = self._artist_with_songs(rows)
        ArtistSongState.objects.update_or_create(pk=1, defaults={"ready": True})
        full = {ordering: self._walk(artist, ordering) for ordering in ("title", "-albumYear")}

        for ordering, params in (
            ("title", {}),
            ("title", {"ordering": "title"}),
            ("-albumYear", {"ordering": "-albumYear"}),
        ):
            for song in songs:
                expected = full[ordering][full[ordering].index(song.title) :]
                response = self.api_client.get(
                    path=reverse(self.list_endpoint),
                    data={
                        "artist": str(artist.uuid),
                        "from": str(song.pk),
                        "pageSize": 1,
                        "withTotal": "true",
                        **params,
                    },
                )
                assert response.data["overallTotal"] == len(expected)
                seen = [r["title"] for r in response.data["results"]]
                while response.data["next"]:
                    response = self.api_client.get(response.data["next"])
                    assert response.status_code == status.HTTP_200_OK, response.content
                    assert response.data["overallTotal"] is None
                    seen += [r["title"] for r in response.data["results"]]
                assert seen == expected, (params, song.title)

    def test_empty_from_is_ignored(self):
        artist, _ = self._artist_with_songs([("A", 2000)])
        ArtistSongState.objects.update_or_create(pk=1, defaults={"ready": True})

        response = self.api_client.get(path=reverse(self.list_endpoint), data={"artist": str(artist.uuid), "from": ""})

        assert response.status_code == status.HTTP_200_OK, response.content
        assert [song["title"] for song in response.data["results"]] == ["A"]

    def test_empty_from_keeps_the_total_on_next_pages(self):
        artist, _ = self._artist_with_songs([("A", 2000), ("B", 2000)])
        ArtistSongState.objects.update_or_create(pk=1, defaults={"ready": True})

        # Without `playable` the artist index serves the list, with it the generic keyset does.
        for extra in ({}, {"playable": "true"}):
            response = self.api_client.get(
                path=reverse(self.list_endpoint),
                data={"artist": str(artist.uuid), "from": "", "pageSize": 1, "with_total": "true", **extra},
            )
            assert response.data["overallTotal"] == 2, extra
            response = self.api_client.get(response.data["next"])

            assert response.status_code == status.HTTP_200_OK, response.content
            assert response.data["overallTotal"] == 2, extra
            assert [song["title"] for song in response.data["results"]] == ["B"], extra

    def test_from_outside_the_artist_list_is_404(self):
        artist, _ = self._artist_with_songs([("A", 2000)])
        ArtistSongState.objects.update_or_create(pk=1, defaults={"ready": True})

        response = self.api_client.get(
            path=reverse(self.list_endpoint), data={"artist": str(artist.uuid), "from": str(uuid4())}
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_filtered_artist_from_pages_follow_next_in_title_order(self):
        artist, songs = self._artist_with_songs([("C", 2000), ("A", 2000), ("D", 2000), ("B", 2000)])

        # The artist index is not ready here: the generic keyset does not read it.
        for extra in ({}, {"ordering": "title"}):
            response = self.api_client.get(
                path=reverse(self.list_endpoint),
                data={
                    "artist": str(artist.uuid),
                    "playable": "true",
                    "from": str(songs[3].pk),
                    "pageSize": 1,
                    "with_total": "true",
                    **extra,
                },
            )
            assert response.data["overallTotal"] == 3
            seen = [r["title"] for r in response.data["results"]]
            while response.data["next"]:
                response = self.api_client.get(response.data["next"])
                assert response.status_code == status.HTTP_200_OK, response.content
                assert response.data["overallTotal"] is None
                seen += [r["title"] for r in response.data["results"]]

            assert seen == ["B", "C", "D"], extra

    def test_unsupported_ordering_and_filters_are_rejected(self):
        ArtistSongState.objects.update_or_create(pk=1, defaults={"ready": True})
        for extra in (
            {"page": 1, "cursor": "invalid"},
            {"page": 1, "unknown": "true"},
        ):
            response = self.api_client.get(path=reverse(self.list_endpoint), data={"artist": str(uuid4()), **extra})
            assert response.status_code == status.HTTP_400_BAD_REQUEST, extra

    def test_explicit_page_keeps_numbered_pagination_and_count(self):
        artist, _ = self._artist_with_songs([("B", 2000), ("A", 2000)])
        response = self.api_client.get(
            path=reverse(self.list_endpoint),
            data={"artist": str(artist.uuid), "ordering": "title", "page": 1, "page_size": 1},
        )

        assert response.status_code == status.HTTP_200_OK, response.content
        assert response.data["overallTotal"] == response.data["totalPages"] == 2
        assert response.data["page"] == 1
        assert [song["title"] for song in response.data["results"]] == ["A"]

        second = self.api_client.get(response.data["next"])
        assert second.data["page"] == 2
        assert [song["title"] for song in second.data["results"]] == ["B"]
        previous = self.api_client.get(second.data["previous"])
        assert previous.data["page"] == 1

    def test_numbered_playback_honors_genre_and_start_song(self):
        artist, songs = self._artist_with_songs([("A", 2000), ("B", 2000), ("C", 2000), ("D", 2000)])
        other_genre = self.model_fixture_factory.create_genre("Jazz")
        Song.objects.filter(pk=songs[2].pk).update(youtube_video_id=None)
        install_song_graph({self.genre: songs[:3], other_genre: [songs[3]]})
        response = self.api_client.get(
            path=reverse(self.list_endpoint),
            data={
                "artist": str(artist.uuid),
                "ordering": "title",
                "page": 1,
                "playable": "true",
                "genre": str(self.genre.uuid),
                "from": str(songs[1].uuid),
            },
        )

        assert response.status_code == status.HTTP_200_OK, response.content
        assert response.data["overallTotal"] == 1
        assert [song["title"] for song in response.data["results"]] == ["B"]

    def test_genre_panel_honors_artist_through_uuid_cursor_pages(self):
        artist, songs = self._artist_with_songs([("A", 2000), ("B", 2000), ("C", 2000)])
        songs[2].artists.remove(artist)
        response = self.api_client.get(
            path=reverse(self.list_endpoint),
            data={
                "artist": str(artist.uuid),
                "genre": str(self.genre.uuid),
                "with_total": "false",
                "page_size": 1,
            },
        )

        assert response.status_code == status.HTTP_200_OK, response.content
        assert response.data["page"] is None
        assert len(response.data["results"]) == 1

        second = self.api_client.get(response.data["next"])
        assert second.status_code == status.HTTP_200_OK, second.content
        assert second.data["next"] is None
        assert {item["title"] for item in response.data["results"] + second.data["results"]} == {"A", "B"}

    def test_other_filters_and_orderings_take_the_generic_cursor(self):
        artist, _ = self._artist_with_songs([("B", 2000), ("A", 2000), ("C", 2000)])

        # The artist index is not ready here: the generic keyset does not read it.
        for extra, expected in (
            ({"ordering": "-title"}, ["C", "B", "A"]),
            ({"ordering": "title", "playable": "true"}, ["A", "B", "C"]),
        ):
            response = self.api_client.get(
                path=reverse(self.list_endpoint), data={"artist": str(artist.uuid), "pageSize": 2, **extra}
            )
            assert response.status_code == status.HTTP_200_OK, response.content
            second = self.api_client.get(response.data["next"])
            assert [r["title"] for r in response.data["results"] + second.data["results"]] == expected

    def test_playable_first_takes_the_generic_list_in_both_pagination_modes(self):
        artist, songs = self._artist_with_songs([("B", 2000), ("A", 2000), ("C", 2000)])
        Song.objects.filter(pk=songs[1].pk).update(youtube_video_id=None)
        ArtistSongState.objects.update_or_create(pk=1, defaults={"ready": True})
        params = {"artist": str(artist.uuid), "ordering": "title", "playableFirst": "true", "pageSize": 2}

        for mode in ({}, {"page": 1}):
            response = self.api_client.get(path=reverse(self.list_endpoint), data={**params, **mode})
            assert response.status_code == status.HTTP_200_OK, response.content
            second = self.api_client.get(response.data["next"])
            assert [r["title"] for r in response.data["results"] + second.data["results"]] == ["B", "C", "A"], mode

    def test_artist_index_pages_count_on_request_and_accept_legacy_cursors(self):
        artist, songs = self._artist_with_songs([("B", 2000), ("A", 2000)])
        ArtistSongState.objects.update_or_create(pk=1, defaults={"ready": True})
        legacy = base64.urlsafe_b64encode(json.dumps(["A", str(songs[1].pk)]).encode()).decode()

        counted = self.api_client.get(
            path=reverse(self.list_endpoint), data={"artist": str(artist.uuid), "withTotal": "true"}
        )
        resumed = self.api_client.get(
            path=reverse(self.list_endpoint), data={"artist": str(artist.uuid), "cursor": legacy}
        )

        assert counted.data["overallTotal"] == 2
        assert [r["title"] for r in resumed.data["results"]] == ["B"]

    def test_invalid_cursor_is_rejected(self):
        ArtistSongState.objects.update_or_create(pk=1, defaults={"ready": True})

        response = self.api_client.get(
            path=reverse(self.list_endpoint), data={"artist": str(uuid4()), "cursor": "not-a-cursor"}
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_forged_cursors_are_rejected(self):
        ArtistSongState.objects.update_or_create(pk=1, defaults={"ready": True})
        for payload in (
            ["x", 5],
            ["x", [1]],
            ["\x00", str(uuid4())],
            [1, "-albumYear", 2000, str(uuid4())],
        ):
            cursor = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()

            response = self.api_client.get(
                path=reverse(self.list_endpoint), data={"artist": str(uuid4()), "cursor": cursor}
            )

            assert response.status_code == status.HTTP_400_BAD_REQUEST, payload

    def _artist_with_policies(self):
        """Every playability class, with tied titles and years and songs without a year."""
        genre = self.model_fixture_factory.create_genre("Rock")
        artist = self.model_fixture_factory.create_artist("Handel")
        allowed_fr = {"mode": "allowed", "countries": ["FR"]}
        blocked_fr = {"mode": "blocked", "countries": ["FR"]}
        rows = [
            ("b", 2000, {}),
            ("a", None, {"youtube_video_id": None}),
            ("same", 2010, {"youtube_region_restriction": allowed_fr}),
            ("same", 2010, {"youtube_region_restriction": blocked_fr}),
            ("same", None, {"youtube_region_restriction": {"mode": "allowed", "countries": []}}),
            ("c", 1990, {"youtube_region_restriction": {"mode": "blocked", "countries": []}}),
            ("d", None, {"youtube_region_restriction": {"mode": "unrestricted", "countries": []}}),
            ("e", 2000, {"youtube_unplayable_reason": "not_embeddable"}),
            ("f", None, {}),
        ]
        songs = []
        for title, year, fields in rows:
            song = self.model_fixture_factory.create_song(title=title, genre=genre, first_release_year=year, **fields)
            song.artists.add(artist)
            songs.append(song)
        install_song_graph({genre: songs})
        rebuild_artist_song()
        return artist, songs

    def _get(self, path, params=None, country=None):
        headers = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted", "HTTP_X_VIEWER_COUNTRY": country} if country else {}
        return self.api_client.get(path, params, **headers)

    def _pages(self, params, country):
        """Every page from the requested one following `next`, then `previous` of the last one."""
        response = self._get(reverse(self.list_endpoint), params, country)
        seen = []
        while True:
            if response.status_code != status.HTTP_200_OK:
                return [*seen, response.status_code]
            data = response.data
            seen.append(
                (
                    [str(r["uuid"]) for r in data["results"]],
                    data["overallTotal"],
                    data["page"],
                    data["next"],
                    data["previous"],
                )
            )
            if data["next"] is None:
                return seen
            response = self._get(data["next"], country=country)

    @override_settings(VIEWER_CONTEXT_TOKEN="trusted")
    def test_numbered_projection_pages_match_the_generic_list(self):
        artist, songs = self._artist_with_policies()
        filters = (
            {},
            {"playable": "true"},
            {"playable": "false"},
            {"playable": "1"},
            {"playable": "TRUE"},
            {"playableFirst": "true"},
            {"from": "", "playableFirst": "true"},
            {"playable": "true", "from": str(songs[0].pk)},
            {"playable": "true", "from": str(songs[2].pk)},
            {"from": str(songs[4].pk)},
            {"from": str(songs[5].pk)},
            {"from": str(uuid4())},
        )
        pages = (
            {"page": 1},
            {"page": "last"},
            {"page": 99},
            {"page": 10**20},
            {"page": 1, "withTotal": "false"},
            {"page": 2, "withTotal": "false"},
        )
        cases = [
            (country, {"artist": str(artist.uuid), "ordering": ordering, "pageSize": 2, **extra, **page})
            for country in (None, "FR", "DE")
            for ordering in ("title", "-albumYear")
            for extra in filters
            for page in pages
        ]

        projected = [self._pages(params, country) for country, params in cases]
        ArtistSongState.objects.update(ready=False, fingerprint=None)
        for (country, params), expected in zip(cases, projected, strict=True):
            assert self._pages(params, country) == expected, (country, params)

    def test_numbered_pages_of_a_filter_no_song_matches_are_empty(self):
        artist, _ = self._artist_with_policies()
        ArtistSong.objects.filter(artist_id=artist.pk).update(playback_policy=None)

        for page in ({"page": 1}, {"page": "last"}, {"page": 1, "withTotal": "false"}):
            params = {"artist": str(artist.uuid), "ordering": "title", "playable": "true", **page}
            response = self.api_client.get(path=reverse(self.list_endpoint), data=params)

            assert response.status_code == status.HTTP_200_OK, (page, response.content)
            assert response.data["results"] == [], page

    def _sql_of_numbered_page(self, artist, extra):
        params = {"artist": str(artist.uuid), "ordering": "title", "page": 1, "pageSize": 2, **extra}
        with CaptureQueriesContext(connection) as queries:
            response = self.api_client.get(path=reverse(self.list_endpoint), data=params)
        assert response.status_code == status.HTTP_200_OK, response.content
        return [query["sql"] for query in queries.captured_queries]

    @staticmethod
    def _reads_projection(sql):
        """Whether no statement sorts or counts songs: a refused projection is still named in the SQL that checks it."""
        return not [query for query in sql if 'FROM "grow_song"' in query and ("COUNT(" in query or "LIMIT" in query)]

    def test_numbered_artist_page_reads_the_projection_without_sorting_songs(self):
        artist, songs = self._artist_with_policies()
        for extra in ({}, {"playable": "true"}, {"playableFirst": "true"}, {"from": str(songs[0].pk)}):
            for ordering in ("title", "-albumYear"):
                sql = self._sql_of_numbered_page(artist, {**extra, "ordering": ordering})

                assert any('FROM "grow_artist_song"' in query for query in sql), extra
                assert self._reads_projection(sql), extra

    def test_stale_projection_only_serves_pages_without_playability(self):
        artist, _ = self._artist_with_policies()
        ArtistSongState.objects.update(fingerprint="0" * 64)

        assert self._reads_projection(self._sql_of_numbered_page(artist, {}))
        for extra in ({"playable": "true"}, {"playableFirst": "true"}):
            assert not self._reads_projection(self._sql_of_numbered_page(artist, extra)), extra

    def test_artist_without_visible_projection_rows_takes_the_generic_list(self):
        """What a request whose snapshot predates a table swap sees."""
        artist, songs = self._artist_with_policies()
        ArtistSong.objects.filter(artist_id=artist.pk).delete()
        params = {"artist": str(artist.uuid), "ordering": "title", "page": 1, "from": str(songs[0].pk)}

        response = self.api_client.get(path=reverse(self.list_endpoint), data=params)

        assert response.status_code == status.HTTP_200_OK, response.content
        assert str(songs[0].pk) in [str(row["uuid"]) for row in response.data["results"]]

    def test_unbuilt_projection_is_not_read_by_numbered_pages(self):
        artist, _ = self._artist_with_policies()
        ArtistSongState.objects.update(ready=False)

        assert not self._reads_projection(self._sql_of_numbered_page(artist, {}))
