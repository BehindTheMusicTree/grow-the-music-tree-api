import re
from contextlib import contextmanager
from io import StringIO
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status
from rest_framework.throttling import ScopedRateThrottle

from grow.model.album.Album import Album
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.song.Song import Song
from grow.model.song_search.SongSearch import SongSearch
from grow.model.song_search.SongSearchManager import (
    BAND_MATCHES_MAX,
    HEAD_RANK_MIN,
    RANK_CAP,
    TIER_BONUSES,
    TIER_MATCHES,
    TOP_BAND,
    TOP_RANK_MIN,
    GenreFilter,
)
from grow.model.song_search.SongSearchState import SongSearchState
from grow.serializer.model.song.search import SEARCH_LIMIT_MAX
from grow.song_search.rebuild import is_current, queue_song_search_build, rebuild_song_search
from grow.youtube_regions import attemptable_sql
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_song_graph, move_song_genre

# RFC 5737 documentation addresses: synthetic clients, never real visitors.
CLIENT_A = "192.0.2.10"
CLIENT_B = "192.0.2.20"
FORGED_CLIENT = "203.0.113.99"
TRAEFIK_PEER = "10.0.0.5"
CLOUDFLARE_EDGE_1 = "198.51.100.1"
CLOUDFLARE_EDGE_2 = "198.51.100.2"


class TestSongSearchValidation(AppTestCase):
    def setUp(self):
        super().setUp()
        self.api_client.credentials()

    def search(self, **params):
        return self.api_client.get(path=reverse("song-search"), data=params)

    def test_query_too_short_or_long_then_400(self):
        assert self.search(q="a").status_code == status.HTTP_400_BAD_REQUEST
        assert self.search(q="a" * 101).status_code == status.HTTP_400_BAD_REQUEST
        assert self.search().status_code == status.HTTP_400_BAD_REQUEST

    def test_limit_and_filters_validated(self):
        assert self.search(q="numb", limit=SEARCH_LIMIT_MAX + 1).status_code == status.HTTP_400_BAD_REQUEST
        assert self.search(q="numb", limit=0).status_code == status.HTTP_400_BAD_REQUEST
        assert self.search(q="numb", genre="maybe").status_code == status.HTTP_400_BAD_REQUEST
        assert self.search(q="numb", playable="sometimes").status_code == status.HTTP_400_BAD_REQUEST

    def test_throttled_per_client(self):
        cache.clear()
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"song-search": "2/min"}):
            codes = [self.search(q="a").status_code for _ in range(3)]

        assert codes == [status.HTTP_400_BAD_REQUEST, status.HTTP_400_BAD_REQUEST, status.HTTP_429_TOO_MANY_REQUESTS]

    @contextmanager
    def song_search_quota(self, num_proxies: int):
        cache.clear()
        try:
            with (
                override_settings(REST_FRAMEWORK={**settings.REST_FRAMEWORK, "NUM_PROXIES": num_proxies}),
                patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"song-search": "2/min"}),
            ):
                yield
        finally:
            cache.clear()

    def search_from(self, remote_addr: str, forwarded_for: str | None = None) -> int:
        headers = {} if forwarded_for is None else {"HTTP_X_FORWARDED_FOR": forwarded_for}
        response = self.api_client.get(path=reverse("song-search"), data={"q": "a"}, REMOTE_ADDR=remote_addr, **headers)
        return response.status_code

    def test_direct_mode_isolates_clients_by_peer_address(self):
        with self.song_search_quota(num_proxies=0):
            codes = [
                self.search_from(CLIENT_A),
                self.search_from(CLIENT_A, FORGED_CLIENT),
                self.search_from(CLIENT_A, f"{FORGED_CLIENT}, {FORGED_CLIENT}"),
                self.search_from(CLIENT_B),
            ]

        # Forwarded headers are ignored without a trusted proxy: only the peer address distinguishes clients.
        assert codes == [400, 400, status.HTTP_429_TOO_MANY_REQUESTS, 400]

    def test_trusted_proxy_mode_keeps_client_across_route_changes(self):
        with self.song_search_quota(num_proxies=2):
            codes = [
                self.search_from(TRAEFIK_PEER, f"{CLIENT_A}, {CLOUDFLARE_EDGE_1}"),
                self.search_from(TRAEFIK_PEER, f"{FORGED_CLIENT}, {CLIENT_A}, {CLOUDFLARE_EDGE_2}"),
                self.search_from(TRAEFIK_PEER, f"{CLIENT_A}, {CLOUDFLARE_EDGE_2}"),
                self.search_from(TRAEFIK_PEER, f"{CLIENT_B}, {CLOUDFLARE_EDGE_1}"),
            ]

        # The client is the second-to-last entry: a forged prefix or another edge must not change its bucket.
        assert codes == [400, 400, status.HTTP_429_TOO_MANY_REQUESTS, 400]

    def test_exhausted_song_search_does_not_block_other_searches(self):
        # The other scopes need a low rate too: at 120/min, a bucket shared across scopes would never reach 429 here.
        with (
            self.song_search_quota(num_proxies=0),
            patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"artist-search": "2/min", "genre-search": "2/min"}),
        ):
            assert [self.search_from(CLIENT_A) for _ in range(3)] == [400, 400, status.HTTP_429_TOO_MANY_REQUESTS]
            for name in ("artist-search", "genre-search"):
                response = self.api_client.get(path=reverse(name), data={"q": "a"}, REMOTE_ADDR=CLIENT_A)
                assert response.status_code != status.HTTP_429_TOO_MANY_REQUESTS, name


class TestSongSearch(AppTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.api_client.credentials()
        self.factory = self.model_fixture_factory
        self.rock = self.factory.create_genre("Rock")
        self.assigned: dict = {self.rock: []}

    def song(self, title: str, *artists: str, genre=..., **kwargs) -> Song:
        genre = self.rock if genre is ... else genre
        song = self.factory.create_song(title, genre, **kwargs)
        if genre is not None:
            self.assigned.setdefault(genre, []).append(song)
        for name in artists:
            song.artists.add(self.factory.create_artist(name))
        return song

    def assign_genres(self) -> None:
        install_song_graph(self.assigned)

    def search(self, q: str, **params):
        return self.api_client.get(path=reverse("song-search"), data={"q": q, **params})

    def titles(self, q: str, **params) -> list[str]:
        response = self.search(q, **params)
        assert response.status_code == status.HTTP_200_OK, response.content
        return [item["title"] for item in response.data]

    def test_rebuild_only_if_not_ready_is_a_noop_once_built(self):
        assert rebuild_song_search(only_if_not_ready=True) == 0
        rebuilt_on = SongSearchState.load().rebuilt_on

        assert rebuild_song_search(only_if_not_ready=True) is None
        assert SongSearchState.load().rebuilt_on == rebuilt_on

    def test_not_rebuilt_yet_then_503(self):
        self.song("Comfortably Numb", "Pink Floyd")

        response = self.search("numb")

        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert response.json()["details"]["code"] == "search_unavailable"

    def test_anonymous_search_then_result_shape(self):
        song = self.song("Comfortably Numb", "Pink Floyd", first_release_year=1979)
        self.assign_genres()
        rebuild_song_search()

        (item,) = self.search("numb").json()

        artist = song.artists.get()
        assert item == {
            "uuid": str(song.uuid),
            "title": "Comfortably Numb",
            "artists": [{"uuid": str(artist.uuid), "name": "Pink Floyd", "isSpecialPurpose": False}],
            "genre": {"uuid": str(self.rock.uuid), "name": "Rock"},
            "youtubeVideo": {
                "id": "dQw4w9WgXcQ",
                "unplayableReason": None,
                "viewCount": None,
                "availability": {"status": "unknown", "reason": None, "country": None},
            },
            "firstReleaseYear": 1979,
        }

    @override_settings(VIEWER_CONTEXT_TOKEN="trusted")
    def test_regional_search_filters_before_limits_and_scopes_cache(self):
        blocked = self.song(
            "Numb", recording_count=1000, youtube_region_restriction={"mode": "allowed", "countries": ["FR"]}
        )
        eligible = self.song("Numb live", youtube_region_restriction={"mode": "blocked", "countries": ["FR"]})
        rebuild_song_search()
        self.api_client.credentials(HTTP_X_VIEWER_CONTEXT_TOKEN="trusted", HTTP_X_VIEWER_COUNTRY="AL")
        assert self.titles("numb", playable=True, limit=1) == [eligible.title]
        response = self.search("numb", playable=False, limit=1)
        assert response.json()[0]["uuid"] == str(blocked.uuid)
        assert response.json()[0]["youtubeVideo"]["availability"]["reason"] == "region_blocked"
        assert response["Cache-Control"] == "private, no-store"
        self.api_client.credentials(HTTP_X_VIEWER_CONTEXT_TOKEN="trusted", HTTP_X_VIEWER_COUNTRY="FR")
        assert self.titles("numb", playable=True, limit=1) == [blocked.title]

    def test_invalid_bearer_token_is_ignored(self):
        self.song("Comfortably Numb")
        rebuild_song_search()
        self.api_client.credentials(HTTP_AUTHORIZATION="Bearer not-a-grow-token")

        assert self.search("numb").status_code == status.HTTP_200_OK

    def test_accent_case_and_punctuation_folded(self):
        self.song("Jóga", "Björk")
        self.song("Back in Black", "AC/DC")
        self.song("Paper Planes", "M.I.A.")
        rebuild_song_search()

        assert self.titles("JOGA") == ["Jóga"]
        assert self.titles("bjork") == ["Jóga"]
        assert self.titles("ac/dc") == self.titles("ac dc") == ["Back in Black"]
        assert self.titles("m.i.a paper") == ["Paper Planes"]

    def test_every_word_as_a_prefix_in_any_order(self):
        self.song("Bohemian Rhapsody", "Queen")
        self.song("Bohemian Like You", "The Dandy Warhols")
        rebuild_song_search()

        assert self.titles("queen bohem") == self.titles("bohemian que") == ["Bohemian Rhapsody"]
        assert self.titles("rhapsody dandy") == []

    def test_possessive_artist_does_not_require_an_s_word(self):
        self.song("Knights of Cydonia", "Muse")
        self.song("Life's Good", "Artist")
        rebuild_song_search()

        for apostrophe in ("'", "\u2019"):
            assert self.titles(f"Muse{apostrophe}s knights of cydonia") == ["Knights of Cydonia"]
            assert self.titles(f"Life{apostrophe}s Good") == ["Life's Good"]
        assert self.titles("Life Good") == ["Life's Good"]
        assert self.titles("muse s") == []

    def test_popular_word_match_competes_with_more_than_a_page_of_exact_titles(self):
        for _ in range(10):
            self.song("Cydonia", youtube_video_id=None)
        self.song("Cydonia", recording_count=100, youtube_view_count=10**7)
        self.song("Knights of Cydonia", "Muse", recording_count=28, youtube_view_count=10485)
        self.assign_genres()
        rebuild_song_search()

        assert self.titles("cydonia") == ["Cydonia", "Knights of Cydonia", *(["Cydonia"] * 6)]

    def test_obscure_title_prefixes_do_not_push_out_a_popular_word_match(self):
        for _ in range(5):
            self.song("Cydonia", youtube_video_id=None)
        for _ in range(8):
            self.song("Cydonian Sky", recording_count=8)
        self.song("Knights of Cydonia", "Muse", recording_count=200, youtube_view_count=10**9)
        self.assign_genres()
        rebuild_song_search()

        assert self.titles("cydonia")[0] == "Knights of Cydonia"

    def test_popularity_can_outweigh_both_title_bonuses(self):
        self.song("Numb Remix", genre=None, youtube_video_id=None)
        self.song("Numb", genre=None, youtube_video_id=None)
        self.song("Comfortably Numb", recording_count=200, youtube_view_count=10**9)
        rebuild_song_search()

        assert self.titles("numb") == ["Comfortably Numb", "Numb", "Numb Remix"]

    def test_title_prefix_kept_past_many_more_popular_word_matches(self):
        for i in range(9):
            self.song(f"Hit {i}", "Love Band", recording_count=200, youtube_view_count=10**9)
        self.song("Lovesick", youtube_view_count=10**7)
        self.assign_genres()
        rebuild_song_search()

        assert self.titles("love", limit=2)[0] == "Lovesick"

    def test_rank_puts_genre_then_playable_first(self):
        self.song("Lithium Genreless", genre=None)
        self.song("Lithium Unplayable", youtube_video_id=None)
        self.song("Lithium Both")
        self.song("Lithium Neither", genre=None, youtube_video_id=None)
        self.assign_genres()
        rebuild_song_search()

        assert self.titles("lithium") == [
            "Lithium Both",
            "Lithium Unplayable",
            "Lithium Genreless",
            "Lithium Neither",
        ]

    def test_artist_name_alone_finds_their_songs_by_popularity(self):
        self.song("Lithium", "Nirvana", youtube_view_count=10)
        self.song("Smells Like Teen Spirit", "Nirvana", youtube_view_count=10**8)
        rebuild_song_search()

        assert self.titles("nirvana") == ["Smells Like Teen Spirit", "Lithium"]

    def test_genre_and_playable_filters_and_genreless_results(self):
        self.song("Heart Genre")
        self.song("Heart Genreless", genre=None)
        self.song("Heart Unplayable", youtube_video_id=None)
        self.assign_genres()
        rebuild_song_search()

        assert self.titles("heart", genre="without") == ["Heart Genreless"]
        assert self.titles("heart", genre="with") == ["Heart Genre", "Heart Unplayable"]
        assert self.titles("heart", playable="false") == ["Heart Unplayable"]
        assert self.titles("heart", genre="with", playable="true") == ["Heart Genre"]
        (genreless,) = self.search("heart genreless").json()
        assert genreless["genre"] is None

    def test_limit(self):
        for i in range(5):
            self.song(f"Song {i}")
        rebuild_song_search()

        assert len(self.titles("song", limit=3)) == 3

    def test_punctuation_only_query_then_empty(self):
        self.song("Comfortably Numb")
        rebuild_song_search()

        assert self.titles("?!") == []

    def tier_statements(self, query: str, limit: int) -> list[str]:
        with CaptureQueriesContext(connection) as queries:
            SongSearch.objects.search(query, limit)
        return [q["sql"] for q in queries if "FROM grow_song_search " in q["sql"] and "set_config" not in q["sql"]]

    def test_strong_exact_matches_filling_the_limit_skip_the_later_tiers(self):
        self.song("Numb", youtube_view_count=10**7)
        self.song("Numb", youtube_view_count=10**7)
        self.assign_genres()
        rebuild_song_search()

        (exact,) = self.tier_statements("numb", limit=2)
        assert 'title_key COLLATE "C" = ' in exact

    def test_strong_title_matches_filling_the_limit_skip_the_word_tier(self):
        self.song("Numb", youtube_view_count=10**7)
        self.song("Numb Remix", youtube_view_count=10**7)
        self.assign_genres()
        rebuild_song_search()

        with patch("grow.model.song_search.SongSearchManager.HEAD_RANK_MIN", 0):
            statements = self.tier_statements("numb", limit=2)

        assert len(statements) == 2
        assert not any("to_tsquery" in statement for statement in statements)

    def test_title_prefix_short_of_head_matches_sorts_the_title_range(self):
        self.song("Numb Remix")
        self.song("Numb Reprise")
        rebuild_song_search()

        with patch("grow.model.song_search.SongSearchManager.HEAD_RANK_MIN", 10**6):
            statements = self.tier_statements("numb", limit=1)

        assert statements[2].startswith("WITH titles AS MATERIALIZED")
        # The word tier follows: the range read was enough.
        assert "to_tsquery" in statements[3]

    def test_title_prefix_over_the_bound_walks_the_rank_index(self):
        self.song("Numb Remix")
        self.song("Numb Reprise")
        rebuild_song_search()

        with (
            patch("grow.model.song_search.SongSearchManager.HEAD_RANK_MIN", 10**6),
            patch("grow.model.song_search.SongSearchManager.TITLE_MATCHES_MAX", 1),
        ):
            statements = self.tier_statements("numb", limit=5)

        assert statements[2].startswith("WITH titles AS MATERIALIZED")
        assert "WHERE title_key COLLATE" in statements[3]
        assert "to_tsquery" not in statements[3]

    def test_word_short_of_title_matches_does_not_walk_the_rank_index(self):
        self.song("Numb")
        self.song("Encore", "Numb Band")
        rebuild_song_search()

        *_, band, everything = self.tier_statements("numb", limit=5)

        assert band.startswith("WITH band AS MATERIALIZED")
        assert everything.startswith("WITH matches AS MATERIALIZED")
        assert self.titles("numb") == ["Numb", "Encore"]

    def test_best_ranked_matches_filling_the_limit_skip_the_full_read(self):
        self.song("Encore", "Numb Band", recording_count=200, youtube_view_count=10**9)
        rebuild_song_search()

        with patch("grow.model.song_search.SongSearchManager.HEAD_RANK_MIN", 10**6):
            statements = self.tier_statements("numb", limit=1)

        assert statements[-1].startswith("WITH band AS MATERIALIZED")

    def test_word_found_among_the_head_skips_the_band(self):
        self.song("Encore", "Numb Band", recording_count=200, youtube_view_count=10**9)
        rebuild_song_search()

        with patch("grow.model.song_search.SongSearchManager.HEAD_RANK_MIN", 0):
            statements = self.tier_statements("numb", limit=1)

        assert statements[-1].startswith("WITH head AS MATERIALIZED")
        assert not any(statement.startswith("WITH band") for statement in statements)

    def test_word_with_many_best_ranked_matches_walks_the_rank_index(self):
        self.song("Encore", "Numb Band")
        self.song("Outro", "Numb Band")
        rebuild_song_search()

        with patch("grow.model.song_search.SongSearchManager.BAND_MATCHES_MAX", 1):
            statements = self.tier_statements("numb", limit=5)

        assert statements[-1].startswith("SELECT track_id, rank_score FROM (SELECT")
        assert "WHERE document @@" in statements[-1]

    def test_playable_is_probed_on_the_sorted_matches_only(self):
        self.song("Encore", "Numb Band")
        self.song("Outro", "Numb Band")
        rebuild_song_search()

        # Within the bound of the best ranked matches, then over it.
        for bound in (BAND_MATCHES_MAX, 1):
            with (
                patch("grow.model.song_search.SongSearchManager.BAND_MATCHES_MAX", bound),
                patch("grow.model.song_search.SongSearchManager.HEAD_RANK_MIN", 10**6),
                CaptureQueriesContext(connection) as queries,
            ):
                SongSearch.objects.search("numb", limit=1, playable=True)
            probed = [q["sql"] for q in queries if "FROM grow_song s " in q["sql"]]

            assert probed
            for statement in probed:
                assert statement.index("OFFSET 0) ranked") < statement.index("FROM grow_song s "), (bound, statement)

    def test_tiers_share_one_timeout_budget(self):
        self.song("Numb")
        rebuild_song_search()

        with (
            patch("grow.model.song_search.SongSearchManager.time") as clock,
            CaptureQueriesContext(connection) as queries,
        ):
            clock.monotonic.side_effect = [0, 1, 2, 2.5, 2.75, 2.875]
            SongSearch.objects.search("numb", limit=5)

        timeouts = [re.search(r"set_config\('statement_timeout', '(\d+)'", q["sql"]) for q in queries.captured_queries]
        # Each later read gets what is left; the song fetch gets a full timeout again.
        assert [match.group(1) for match in timeouts if match] == ["3000", "2000", "1000", "500", "250", "125", "3000"]

    def test_same_results_as_merging_all_three_tiers(self):
        self.song("Numb", genre=None, youtube_video_id=None)
        self.song("Numb")
        self.song("Numb Remix", youtube_video_id=None)
        self.song("Numbers", genre=None)
        self.song("Comfortably Numb", recording_count=200, youtube_view_count=10**9)
        self.song("Encore", "Numb Band", genre=None)
        self.assign_genres()
        rebuild_song_search()

        # Each way of reading the title prefix and word tiers: in the head (the usual one, then every row), within their
        # bounds, then over them.
        for head, bound in (
            (HEAD_RANK_MIN, BAND_MATCHES_MAX),
            (0, BAND_MATCHES_MAX),
            (10**6, BAND_MATCHES_MAX),
            (10**6, 0),
        ):
            with (
                patch("grow.model.song_search.SongSearchManager.HEAD_RANK_MIN", head),
                patch("grow.model.song_search.SongSearchManager.BAND_MATCHES_MAX", bound),
                patch("grow.model.song_search.SongSearchManager.TITLE_MATCHES_MAX", bound),
            ):
                for query in ("numb", "numb remix", "nu"):
                    for limit in range(1, 8):
                        for genre in GenreFilter:
                            for playable in (None, True, False):
                                found = SongSearch.objects.search(query, limit, genre, playable)
                                expected = self.all_tiers_merged(query, limit, genre, playable)
                                case = (head, bound, query, limit, genre, playable)
                                assert [song.pk for song in found] == expected, case

    def all_tiers_merged(self, folded: str, limit: int, genre: GenreFilter, playable: bool | None) -> list:
        """Reference: read every tier and rank the combined results in SQL without early exits."""
        filters = {GenreFilter.ANY: "", GenreFilter.WITH: " AND has_genre", GenreFilter.WITHOUT: " AND NOT has_genre"}[
            genre
        ]
        params: dict = {}
        if playable is not None:
            predicate, params = attemptable_sql(None)
            filters += (
                " AND EXISTS (SELECT 1 FROM grow_song s WHERE s.track_id = grow_song_search.track_id"
                f" AND ({predicate}) = %(playable)s)"
            )
            params["playable"] = playable
        tiers = " UNION ALL ".join(
            f"(SELECT track_id, rank_score, {tier} AS tier FROM grow_song_search WHERE {match}{filters}"
            " ORDER BY rank_score DESC, track_id LIMIT %(limit)s)"
            for tier, match in zip(TIER_BONUSES, TIER_MATCHES, strict=True)
        )
        params.update(
            folded=folded,
            prefix=folded + "%",
            tsquery=" & ".join(f"'{token}':*" for token in folded.split()),
            limit=limit,
        )
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT track_id FROM ({tiers}) found GROUP BY track_id"
                f" ORDER BY least(max(rank_score), {RANK_CAP}) + max(tier) DESC,"
                " max(tier) DESC, max(rank_score) DESC, track_id LIMIT %(limit)s",
                params,
            )
            return [row[0] for row in cursor.fetchall()]

    def test_full_word_read_skipped_only_when_it_cannot_change_the_results(self):
        songs = [self.song("Numb", youtube_video_id=None) for _ in range(2)]
        rebuild_song_search()

        # With the exact title bonus, the worst score is just at, then just under, what a match outside the band can reach.
        for rank, reads_all in ((TOP_RANK_MIN - TIER_BONUSES[0], False), (TOP_RANK_MIN - TIER_BONUSES[0] - 1, True)):
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE grow_song_search SET rank_score = %s WHERE track_id = ANY(%s)",
                    [rank, [song.pk for song in songs]],
                )
            statements = self.tier_statements("numb", limit=2)
            assert any(statement.startswith("WITH matches") for statement in statements) == reads_all

    def test_head_indexes_serve_the_best_ranked_reads(self):
        self.song("Song")
        rebuild_song_search()
        heads = [s for s in self.tier_statements("song", limit=5) if s.startswith("WITH head AS MATERIALIZED")]
        assert len(heads) == 2

        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")
            # The other indexes would serve these reads too; dropped until the test rolls back.
            for name in ("document_gin", "top_gin", "title_rank_idx", "playable_title_idx", "rank_idx"):
                cursor.execute(f"DROP INDEX grow_song_search_{name}")
            for statement, index in zip(heads, ("head_title_idx", "head_gin"), strict=True):
                cursor.execute(f"EXPLAIN {statement}")
                plan = "\n".join(row[0] for row in cursor.fetchall())
                assert f"grow_song_search_{index}" in plan, plan
                # On a tiny table the head title index can serve the word read as well.
                cursor.execute(f"DROP INDEX grow_song_search_{index}")

    def test_title_tiers_use_the_title_rank_index(self):
        for i in range(3):
            self.song(f"Song {i}")
        rebuild_song_search()
        statements = self.tier_statements("song", limit=5)

        with connection.cursor() as cursor:
            # On a tiny table, walking the rank index competes with the title index; dropped until the test rolls back.
            cursor.execute("DROP INDEX grow_song_search_rank_idx")
            cursor.execute("SET LOCAL enable_seqscan = off")
            cursor.execute("SET LOCAL enable_bitmapscan = off")
            # The exact tier, then the title range of the prefix tier (after its top rows probe).
            for statement in (statements[0], statements[2]):
                cursor.execute(f"EXPLAIN {statement}")
                plan = "\n".join(row[0] for row in cursor.fetchall())
                assert "grow_song_search_title_rank_idx" in plan, plan

    def test_partial_indexes_serve_playable_titles_and_the_best_ranked_matches(self):
        self.song("Song")
        rebuild_song_search()

        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")
            # The full indexes would serve both reads too; dropped until the test rolls back.
            for name in ("document_gin", "title_rank_idx", "rank_idx"):
                cursor.execute(f"DROP INDEX grow_song_search_{name}")
            for condition, index in (
                ("title_key COLLATE \"C\" = 'song' AND playable", "grow_song_search_playable_title_idx"),
                (f"document @@ to_tsquery('simple', 'song:*') AND {TOP_BAND}", "grow_song_search_top_gin"),
            ):
                cursor.execute(f"EXPLAIN SELECT track_id FROM grow_song_search WHERE {condition}")
                plan = "\n".join(row[0] for row in cursor.fetchall())
                assert index in plan, plan

    def test_query_budget(self):
        for i in range(3):
            self.song(f"Song {i}", f"Artist {i}")
        rebuild_song_search()

        with CaptureQueriesContext(connection) as queries:
            assert len(self.titles("song")) == 3
        # SAVEPOINT/RELEASE of the read transaction excluded: ready+fold, six reads (the exact tier, the prefix
        # tier's head and title range, then the word tier's head, best ranked and full reads, a timeout set before each but the first, then reset), songs,
        # artists.
        assert len([q for q in queries if "SAVEPOINT" not in q["sql"]]) == 15

    def test_cached_until_a_song_write(self):
        song = self.song("Comfortably Numb")
        rebuild_song_search()
        assert self.titles("numb") == ["Comfortably Numb"]

        with CaptureQueriesContext(connection) as queries:
            assert self.titles("numb") == ["Comfortably Numb"]
        assert not queries.captured_queries

        with self.captureOnCommitCallbacks(execute=True):
            Song.objects.update_instance(song, title="Numb")
        assert self.titles("numb") == ["Numb"]

    def test_cached_until_a_song_delete(self):
        album = self.factory.create_album("Meteora")
        self.song("Numb Album Cut", album=album)
        song = self.song("Numb")
        rebuild_song_search()
        assert self.titles("numb") == ["Numb", "Numb Album Cut"]

        with self.captureOnCommitCallbacks(execute=True):
            Song.objects.delete_instance(song)
        assert self.titles("numb") == ["Numb Album Cut"]

        with self.captureOnCommitCallbacks(execute=True):
            Album.objects.delete_instance(album)
        assert self.titles("numb") == []

    def test_orm_writes_keep_projection_in_sync(self):
        song = self.song("Comfortably Numb", "Pink Floyd")
        rebuild_song_search()
        created = self.song("Lithium")

        Song.objects.update_instance(song, youtube_video_id=None)

        assert SongSearch.objects.filter(pk=created.pk).exists()
        assert SongSearch.objects.get(pk=song.pk).playable is False
        assert SongSearch.objects.drift() == {"missing": 0, "orphaned": 0, "stale": 0}
        song.delete()
        assert not SongSearch.objects.filter(pk=song.pk).exists()

    def test_unassigning_a_song_makes_it_genreless_in_the_projection(self):
        # A graph-bound genre cannot be deleted (migration 0132), so the song loses its genre by unassignment.
        grunge = self.factory.create_genre("Grunge")
        song = self.song("Lithium", genre=grunge)
        self.assign_genres()
        rebuild_song_search()

        move_song_genre(song, None)

        assert SongSearch.objects.get(pk=song.pk).has_genre is False
        assert SongSearch.objects.drift() == {"missing": 0, "orphaned": 0, "stale": 0}

    def test_dataset_assignment_decides_has_genre_not_the_column(self):
        legacy = self.factory.create_genre("Legacy Genre")
        rock = self.factory.create_genre("Assigned Genre")
        assigned = self.song("Assigned", genre=legacy)
        unassigned = self.song("Unassigned", genre=legacy)
        install_song_graph({self.rock: [], legacy: [], rock: [assigned]})
        rebuild_song_search()

        assert SongSearch.objects.get(pk=assigned.pk).has_genre is True
        assert SongSearch.objects.get(pk=unassigned.pk).has_genre is False
        assert SongSearch.objects.drift() == {"missing": 0, "orphaned": 0, "stale": 0}

    def test_rebuild_swaps_table_keeping_indexes_and_marks_ready(self):
        self.song("Comfortably Numb")
        with connection.cursor() as cursor:
            cursor.execute("SELECT indexdef FROM pg_indexes WHERE tablename = 'grow_song_search' ORDER BY indexname")
            before = cursor.fetchall()
            cursor.execute("SELECT reloptions FROM pg_class WHERE oid = 'grow_song_search'::regclass")
            (parameters,) = cursor.fetchone()
        assert "autovacuum_vacuum_threshold=200000" in parameters

        assert rebuild_song_search() == 1
        assert rebuild_song_search() == 1

        with connection.cursor() as cursor:
            cursor.execute("SELECT indexdef FROM pg_indexes WHERE tablename = 'grow_song_search' ORDER BY indexname")
            assert cursor.fetchall() == before
            cursor.execute("SELECT reloptions FROM pg_class WHERE oid = 'grow_song_search'::regclass")
            assert cursor.fetchone() == (parameters,)
        state = SongSearchState.load()
        assert state.ready and state.rebuilt_on is not None
        assert SongSearch.objects.drift() == {"missing": 0, "orphaned": 0, "stale": 0}

    def test_check_command_reports_drift(self):
        song = self.song("Comfortably Numb")
        call_command("rebuild_song_search")
        call_command("rebuild_song_search", "--check")

        with connection.cursor() as cursor:
            cursor.execute("UPDATE grow_song_search SET rank_score = -1 WHERE track_id = %s", [song.pk])
        with pytest.raises(CommandError):
            call_command("rebuild_song_search", "--check")


class TestQueueSongSearchBuild(AppTestCase):
    def test_queueing_failure_is_logged_not_raised(self):
        with (
            patch("grow.song_search.rebuild.async_task", side_effect=ConnectionError("redis down")),
            self.assertLogs("grow.bulk_import", level="ERROR"),
        ):
            queue_song_search_build()


class TestSongSearchFingerprint(AppTestCase):
    def setUp(self):
        super().setUp()
        self.factory = self.model_fixture_factory
        self.factory.create_song("Comfortably Numb", self.factory.create_genre("Rock"))

    def test_fingerprint_is_stamped_by_rebuild_and_clean_check_only(self):
        assert SongSearchState.load().fingerprint is None
        rebuild_song_search()
        stamped = SongSearchState.load().fingerprint
        assert stamped and len(stamped) == 64

        SongSearchState.objects.update(fingerprint=None)
        call_command("rebuild_song_search", "--check")
        assert SongSearchState.load().fingerprint == stamped

        SongSearchState.objects.update(fingerprint=None)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE grow_song_search SET rank_score = -1")
        with pytest.raises(CommandError):
            call_command("rebuild_song_search", "--check")
        assert SongSearchState.load().fingerprint is None

    def test_if_stale_skips_a_current_projection_and_rebuilds_a_stale_one(self):
        out = StringIO()
        call_command("rebuild_song_search", "--if-stale", stdout=out)
        assert "rebuilt" in out.getvalue()

        out = StringIO()
        call_command("rebuild_song_search", "--if-stale", stdout=out)
        assert "current" in out.getvalue()

        SongSearchState.objects.update(fingerprint="0" * 64)
        out = StringIO()
        call_command("rebuild_song_search", "--if-stale", stdout=out)
        assert "rebuilt" in out.getvalue()

    def test_redefining_the_routine_changes_the_fingerprint(self):
        rebuild_song_search()
        assert is_current()
        with connection.cursor() as cursor:
            # The cost shows in the stored definition, so changing it stands for a migration redefining the routine.
            cursor.execute("ALTER FUNCTION public.grow_search_norm(text) COST 12345")
        assert not is_current()

    def test_check_and_if_stale_are_mutually_exclusive(self):
        with pytest.raises(CommandError):
            call_command("rebuild_song_search", "--check", "--if-stale")
