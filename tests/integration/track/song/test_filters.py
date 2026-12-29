from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status
from the_music_tree_genre_kit.track.YoutubeUnplayableReason import YoutubeUnplayableReason

from grow.genre_selection_counts.projection import rebuild as rebuild_genre_selection_counts
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents, install_song_graph


class TestCase(AppTestCase):
    list_endpoint = "song-list"

    def setUp(self):
        super().setUp()
        self.rock = self.model_fixture_factory.create_genre("Rock")
        self.jazz = self.model_fixture_factory.create_genre("Jazz")
        self.pink_floyd = self.model_fixture_factory.create_artist("Pink Floyd")
        self.album = self.model_fixture_factory.create_album("The Wall")
        self.matching_track = self.model_fixture_factory.create_song(
            title="Comfortably Numb",
            genre=self.rock,
            artists=[self.pink_floyd],
            album=self.album,
            language="en",
        )
        self.other_track = self.model_fixture_factory.create_song(
            title="So What",
            genre=self.jazz,
            language="fr",
        )

    def _install_graph(self, extra=None, *, classifications=(), **kwargs):
        assignments = {self.rock: [self.matching_track], self.jazz: [self.other_track]}
        assignments.update(extra or {})
        return install_song_graph(assignments, classifications=classifications, **kwargs)

    def _list_uuids(self, **params):
        response = self.api_client.get(path=reverse(self.list_endpoint), data=params)
        assert response.status_code == status.HTTP_200_OK
        return {track["uuid"] for track in response.data["results"]}

    def test_filter_by_title(self):
        self._install_graph()
        assert self._list_uuids(title="comfortably") == {str(self.matching_track.uuid)}

    def test_filter_by_artists_name(self):
        self._install_graph()
        assert self._list_uuids(artists_name="pink floyd") == {str(self.matching_track.uuid)}

    def test_filter_by_artists_name_lists_a_song_once_when_several_artists_match(self):
        floyd_guest = self.model_fixture_factory.create_artist("Pink Floyd Guest")
        type(self.matching_track).objects.get(pk=self.matching_track.pk).artists.add(floyd_guest)
        self._install_graph()
        for params in ({}, {"withTotal": "true"}, {"page": 1}):
            response = self.api_client.get(
                path=reverse(self.list_endpoint), data={"artists_name": "pink floyd", **params}
            )
            assert response.status_code == status.HTTP_200_OK
            assert [t["uuid"] for t in response.data["results"]] == [str(self.matching_track.uuid)]
            if params:
                assert response.data["overallTotal"] == 1

    def test_filter_by_artists_name_folds_accents_and_case(self):
        beyonce = self.model_fixture_factory.create_artist("Beyoncé")
        halo = self.model_fixture_factory.create_song(title="Halo", genre=self.rock, artists=[beyonce])
        self._install_graph({self.rock: [self.matching_track, halo]})
        assert self._list_uuids(artists_name="BEYONCE") == {str(halo.uuid)}
        assert self._list_uuids(artists_name="yoncé") == {str(halo.uuid)}

    def test_filter_by_artists_name_escapes_like_wildcards(self):
        self._install_graph()
        assert self._list_uuids(artists_name="pink%floyd") == set()
        assert self._list_uuids(artists_name="pink_floyd") == set()

    def test_filter_by_artists_name_without_a_matching_artist_skips_the_song_query(self):
        self._install_graph()
        with CaptureQueriesContext(connection) as captured:
            assert self._list_uuids(artists_name="zzyzx") == set()
        assert not any("grow_song" in query["sql"] for query in captured.captured_queries)

    def _artists_name_song_query(self, value: str, **limits) -> tuple[list[str], str]:
        floyd_guest = self.model_fixture_factory.create_artist("Pink Floyd Guest")
        type(self.matching_track).objects.get(pk=self.matching_track.pk).artists.add(floyd_guest)
        # The songs import merge maintains recording_count; set it as that merge would.
        type(floyd_guest).objects.filter(pk__in=[floyd_guest.pk, self.pink_floyd.pk]).update(recording_count=1)
        self._install_graph()
        module = "grow.filtering.filter.ArtistNameFilter"
        with (
            mock.patch(f"{module}.MAX_LISTED_ARTISTS", limits.get("artists", 1_000)),
            mock.patch(f"{module}.MAX_LISTED_SONGS", limits.get("songs", 10_000)),
            CaptureQueriesContext(connection) as captured,
        ):
            response = self.api_client.get(path=reverse(self.list_endpoint), data={"artists_name": value})
        assert response.status_code == status.HTTP_200_OK
        songs = [query["sql"] for query in captured.captured_queries if '"grow_song"' in query["sql"]]
        return [track["uuid"] for track in response.data["results"]], songs[-1]

    def test_filter_by_a_rare_artists_name_filters_on_the_matching_artist_ids(self):
        uuids, sql = self._artists_name_song_query("pink floyd")
        assert uuids == [str(self.matching_track.uuid)]
        assert "grow_search_norm" not in sql
        assert self.pink_floyd.uuid.hex in sql

    def test_filter_by_a_broad_artists_name_matches_the_folded_name_per_row(self):
        for limits in ({"artists": 1}, {"songs": 1}):
            uuids, sql = self._artists_name_song_query("pink floyd", **limits)
            assert uuids == [str(self.matching_track.uuid)]
            assert "grow_search_norm" in sql
            assert self.pink_floyd.uuid.hex not in sql

    def test_filter_by_album_name(self):
        self._install_graph()
        assert self._list_uuids(album_name="the wall") == {str(self.matching_track.uuid)}

    def test_filter_by_genre_name(self):
        self._install_graph()
        assert self._list_uuids(genre_name="rock") == {str(self.matching_track.uuid)}

    def test_filter_by_genre_covers_primary_descendants_regardless_of_video(self):
        self._install_graph()
        prog = self.model_fixture_factory.create_genre("Progressive Rock", parent=self.rock)
        prog_track = self.model_fixture_factory.create_song(title="Echoes", genre=prog, youtube_video_id=None)

        self._install_graph({prog: [prog_track]}, classifications=[(prog, self.rock)])

        assert self._list_uuids(genre=str(self.rock.uuid)) == {str(self.matching_track.uuid), str(prog_track.uuid)}
        assert self._list_uuids(genre=str(prog.uuid)) == {str(prog_track.uuid)}

    def test_filter_by_language(self):
        self._install_graph()
        assert self._list_uuids(language="en") == {str(self.matching_track.uuid)}

    def test_filter_with_no_match_then_empty(self):
        self._install_graph()
        assert self._list_uuids(title="nonexistent") == set()

    def _titles(self, **params):
        response = self.api_client.get(path=reverse(self.list_endpoint), data=params)
        assert response.status_code == status.HTTP_200_OK, response.data
        return [track["title"] for track in response.data["results"]]

    def _with_years(self):
        """Echoes 1971 (album), Wish You Were Here 1975 (first release over its album's 2001), Comfortably Numb and
        Money tied on 1979; So What (no album), Bootleg (non-numeric album year) and Demo (non-four-digit "70") have none."""
        factory = self.model_fixture_factory
        type(self.album).objects.filter(pk=self.album.pk).update(year="1979")
        factory.create_song(title="Echoes", genre=self.rock, album=factory.create_album("Meddle", year="1971"))
        factory.create_song(
            title="Wish You Were Here",
            genre=self.rock,
            album=factory.create_album("Best Of", year="2001"),
            first_release_year=1975,
        )
        factory.create_song(title="Bootleg", genre=self.rock, album=factory.create_album("Live", year="c.70"))
        factory.create_song(title="Demo", genre=self.rock, album=factory.create_album("Demos", year="70"))
        factory.create_song(title="Money", genre=self.rock, album=self.album, first_release_year=1979)
        install_graph_from_parents()

    def test_ordering_by_title_and_album_year(self):
        self._install_graph()
        self._with_years()
        Song = type(self.matching_track)

        def by_pk(*titles):  # pk tie-breaker
            return sorted(titles, key=lambda title: Song.objects.get(title=title).pk)

        tied_titles = by_pk("Comfortably Numb", "Money")
        no_year = by_pk("So What", "Bootleg", "Demo")

        assert self._titles(ordering="title") == [
            "Bootleg",
            "Comfortably Numb",
            "Demo",
            "Echoes",
            "Money",
            "So What",
            "Wish You Were Here",
        ]
        assert self._titles(ordering="-title")[0] == "Wish You Were Here"
        assert self._titles(ordering="albumYear") == ["Echoes", "Wish You Were Here", *tied_titles, *no_year]
        assert self._titles(ordering="-albumYear") == [
            *reversed(tied_titles),
            "Wish You Were Here",
            "Echoes",
            *reversed(no_year),
        ]

    def test_from_starts_at_the_anchor_in_the_active_ordering(self):
        self._install_graph()
        self._with_years()
        Song = type(self.matching_track)

        for mode in ({}, {"page": 1}, {"page": 1, "withTotal": "false"}):
            for ordering in ("title", "-title", "albumYear", "-albumYear", None):
                params = {**mode, **({"ordering": ordering} if ordering else {})}
                full = self._titles(**params)
                for index, title in enumerate(full):
                    anchor = str(Song.objects.get(title=title).pk)
                    assert self._titles(**params, **{"from": anchor}) == full[index:], (mode, ordering, title)

    def test_without_total_defaults_to_pk_order(self):
        self._install_graph()
        self._with_years()
        Song = type(self.matching_track)
        expected = [song.title for song in Song.objects.order_by("pk")]

        for mode in ({}, {"page": 1, "withTotal": "false"}):
            assert self._titles(**mode) == expected
            assert self._titles(**mode, ordering="title") == sorted(expected)

    def _walk(self, **params):
        response = self.api_client.get(path=reverse(self.list_endpoint), data={**params, "pageSize": 2})
        seen = []
        while True:
            assert response.status_code == status.HTTP_200_OK, response.data
            seen += [track["title"] for track in response.data["results"]]
            if response.data["next"] is None:
                return seen
            assert "from=" not in response.data["next"]
            response = self.api_client.get(response.data["next"])

    def test_cursor_pages_walk_every_ordering_without_gaps_or_repeats(self):
        self._install_graph()
        self._with_years()
        Song = type(self.matching_track)

        for ordering in ("title", "-title", "albumYear", "-albumYear", None):
            params = {"ordering": ordering} if ordering else {}
            full = self._titles(**params)
            assert self._walk(**params) == full, ordering
            anchor = str(Song.objects.get(title=full[2]).pk)
            assert self._walk(**params, **{"from": anchor}) == full[2:], ordering

    def test_cursor_total_is_counted_only_on_request(self):
        self._install_graph()
        path = reverse(self.list_endpoint)

        statements: list[str] = []

        def record(execute, sql, params, many, context):
            statements.append(sql)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(record):
            uncounted = self.api_client.get(path=path, data={"pageSize": 1})
        uncounted_queries = len(statements)
        with connection.execute_wrapper(record):
            counted = self.api_client.get(path=path, data={"pageSize": 1, "withTotal": "true"})
        counted_queries = len(statements) - uncounted_queries
        second = self.api_client.get(counted.data["next"])

        assert uncounted.data["overallTotal"] is None
        assert counted.data["overallTotal"] == second.data["overallTotal"] == 2
        assert counted_queries == uncounted_queries + 1

    def test_invalid_total_then_400(self):
        self._install_graph()
        response = self.api_client.get(path=reverse(self.list_endpoint), data={"withTotal": "maybe"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_cursor_with_from_or_another_ordering_then_400(self):
        self._install_graph()
        path = reverse(self.list_endpoint)
        first = self.api_client.get(path=path, data={"ordering": "title", "pageSize": 1})
        cursor = parse_qs(urlparse(first.data["next"]).query)["cursor"][0]

        for params in (
            {"ordering": "title", "cursor": cursor, "from": str(self.matching_track.pk)},
            {"ordering": "-albumYear", "cursor": cursor},
            {"cursor": cursor},
        ):
            response = self.api_client.get(path=path, data=params)
            assert response.status_code == status.HTTP_400_BAD_REQUEST, params

    def test_from_anchor_filtered_out_then_404(self):
        self._install_graph()
        unplayable = self.model_fixture_factory.create_song(title="Gone", genre=self.rock, youtube_video_id=None)

        self._install_graph({self.rock: [self.matching_track, unplayable]})
        response = self.api_client.get(
            path=reverse(self.list_endpoint), data={"playable": "true", "from": str(unplayable.pk)}
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_from_not_a_uuid_then_400(self):
        self._install_graph()
        response = self.api_client.get(path=reverse(self.list_endpoint), data={"from": "nope"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_filter_playable(self):
        self._install_graph()
        factory = self.model_fixture_factory
        no_video = factory.create_song(title="No Video", genre=self.rock, youtube_video_id=None)
        unplayable = factory.create_song(
            title="Private", genre=self.rock, youtube_unplayable_reason=YoutubeUnplayableReason.values[0]
        )
        self._install_graph({self.rock: [self.matching_track, no_video, unplayable]})
        playable = {str(self.matching_track.uuid), str(self.other_track.uuid)}

        assert self._list_uuids(playable="true") == playable
        assert self._list_uuids(playable="false") == {str(no_video.uuid), str(unplayable.uuid)}

    def _with_unplayable(self):
        """`_with_years`, where Echoes, Bootleg and So What lose their video and Money is blocked in France."""
        self._with_years()
        Song = type(self.matching_track)
        Song.objects.filter(title__in=["Echoes", "Bootleg"]).update(youtube_video_id=None)
        Song.objects.filter(title="So What").update(youtube_unplayable_reason=YoutubeUnplayableReason.values[0])
        Song.objects.filter(title="Money").update(youtube_region_restriction={"mode": "blocked", "countries": ["FR"]})

    @override_settings(VIEWER_CONTEXT_TOKEN="trusted")
    def test_playable_first_lists_the_playable_part_then_the_others_in_every_mode(self):
        self._install_graph()
        self._with_unplayable()

        for headers, blocked in (
            ({}, []),
            ({"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted", "HTTP_X_VIEWER_COUNTRY": "FR"}, ["Money"]),
        ):
            for ordering in ("title", "-albumYear", None):
                params = {"ordering": ordering} if ordering else {}
                for mode in ({}, {"page": 1}, {"page": 1, "withTotal": "false"}):
                    # Each part keeps the order of the plain list in the same paging mode.
                    full = self._titles_as(headers, **mode, **params)
                    playable = [t for t in full if t not in ("Echoes", "Bootleg", "So What", *blocked)]
                    expected = playable + [t for t in full if t not in playable]
                    assert self._titles_as(headers, **mode, **params, playableFirst="true") == expected, (
                        mode,
                        ordering,
                    )
                    if not mode:
                        assert self._walk_as(headers, **params, playableFirst="true") == expected, ordering

    def _titles_as(self, headers, **params):
        response = self.api_client.get(path=reverse(self.list_endpoint), data=params, **headers)
        assert response.status_code == status.HTTP_200_OK, response.data
        return [track["title"] for track in response.data["results"]]

    def _walk_as(self, headers, **params):
        response = self.api_client.get(path=reverse(self.list_endpoint), data={**params, "pageSize": 2}, **headers)
        seen = []
        while True:
            assert response.status_code == status.HTTP_200_OK, response.data
            seen += [track["title"] for track in response.data["results"]]
            if response.data["next"] is None:
                return seen
            response = self.api_client.get(response.data["next"], **headers)

    def test_playable_first_cursor_resumes_in_the_unplayable_part(self):
        self._install_graph()
        self._with_unplayable()
        path = reverse(self.list_endpoint)
        params = {"ordering": "title", "playableFirst": "true", "pageSize": 4}

        first = self.api_client.get(path=path, data=params)
        second = self.api_client.get(first.data["next"])

        assert [t["title"] for t in first.data["results"]] == [
            "Comfortably Numb",
            "Demo",
            "Money",
            "Wish You Were Here",
        ]
        assert [t["title"] for t in second.data["results"]] == ["Bootleg", "Echoes", "So What"]
        assert second.data["next"] is None

    def test_playable_first_rejects_from_mismatched_cursors_and_invalid_values(self):
        self._install_graph()
        path = reverse(self.list_endpoint)
        plain = self.api_client.get(path=path, data={"ordering": "title", "pageSize": 1})
        playable_first = self.api_client.get(
            path=path, data={"ordering": "title", "pageSize": 1, "playableFirst": "true"}
        )
        plain_cursor = parse_qs(urlparse(plain.data["next"]).query)["cursor"][0]
        playable_first_cursor = parse_qs(urlparse(playable_first.data["next"]).query)["cursor"][0]

        for params in (
            {"playableFirst": "true", "from": str(self.matching_track.pk)},
            {"ordering": "title", "playableFirst": "true", "cursor": plain_cursor},
            {"ordering": "title", "cursor": playable_first_cursor},
            {"playableFirst": "yes"},
        ):
            response = self.api_client.get(path=path, data=params)
            assert response.status_code == status.HTTP_400_BAD_REQUEST, params

    def test_unknown_ordering_then_400(self):
        self._install_graph()
        response = self.api_client.get(path=reverse(self.list_endpoint), data={"ordering": "genre"})

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_genre_coverage_selects_exact_or_primary_descendants(self):
        self._install_graph()
        child = self.model_fixture_factory.create_genre("Progressive Rock", parent=self.rock)
        child_song = self.model_fixture_factory.create_song(title="Echoes", genre=child, youtube_video_id=None)
        self._install_graph({child: [child_song]}, classifications=[(child, self.rock)])
        genre = str(self.rock.uuid)
        assert self._list_uuids(genre=genre, coverage="genre_only") == {str(self.matching_track.uuid)}
        assert self._list_uuids(genre=genre, coverage="genre_and_subgenres") == {
            str(self.matching_track.uuid),
            str(child_song.uuid),
        }
        assert self.api_client.get(reverse(self.list_endpoint), {"coverage": "genre_only"}).status_code == 400
        assert self.api_client.get(reverse(self.list_endpoint), {"genre": genre, "coverage": "bad"}).status_code == 400
        assert self.api_client.get(reverse(self.list_endpoint), {"genre": genre, "coverage": ""}).status_code == 400

    def test_genre_subgenre_scopes_and_validation(self):
        self._install_graph()
        regional = self.model_fixture_factory.create_genre("Regional rock", tree_name="regional")
        regional_song = self.model_fixture_factory.create_song("Regional song", genre=regional)
        region = self.model_fixture_factory.create_genre("Region")
        self._install_graph(
            {regional: [regional_song], region: []},
            relations=[(regional, self.rock, "expression"), (regional, region, "classification")],
            node_overrides={region: {"isOverview": True}},
        )
        genre = str(self.rock.uuid)
        direct = str(self.matching_track.uuid)
        assert self._list_uuids(genre=genre) == {direct, str(regional_song.uuid)}
        assert self._list_uuids(genre=genre, subgenres="global") == {direct}
        assert self._list_uuids(genre=genre, subgenres="regional") == {direct, str(regional_song.uuid)}
        assert self._list_uuids(genre=genre, subgenres="all") == {direct, str(regional_song.uuid)}
        assert self._list_uuids(genre=genre, subgenres="restricted") == {direct}
        assert self._list_uuids(genre=genre, subgenres="expressions") == {str(regional_song.uuid)}
        assert self._list_uuids(genre=genre, subgenres="extended") == {direct, str(regional_song.uuid)}
        assert self._list_uuids(genre=str(regional.uuid)) == {str(regional_song.uuid)}
        rebuild_genre_selection_counts()
        rows = self.api_client.get(reverse("genre-grouped-selection-counts")).json()["results"]
        counts = {row["genreId"]: row["catalogueCount"] for row in rows}
        # The grouped counts follow the default scope of the song list.
        assert counts[genre] == len(self._list_uuids(genre=genre)) == 2
        for params in (
            {"subgenres": "all"},
            {"genre": genre, "coverage": "genre_only", "subgenres": "all"},
            {"genre": genre, "coverage": "genre_only", "subgenres": "expressions"},
            {"genre": genre, "subgenres": "invalid"},
            {"genre": str(regional.uuid), "subgenres": "global"},
        ):
            assert self.api_client.get(reverse(self.list_endpoint), params).status_code == 400
