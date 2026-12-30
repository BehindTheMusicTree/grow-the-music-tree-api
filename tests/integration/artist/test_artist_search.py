import uuid
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework import status

from grow.model.artist.Artist import SPECIAL_PURPOSE_ARTIST_MBIDS, Artist
from grow.model.artist.ArtistManager import ArtistManager
from grow.model.artist_alias.ArtistAlias import ArtistAlias
from grow.search.cache import invalidate_search_cache
from tests.utils.AppTestCase import AppTestCase


class TestArtistSearch(AppTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.api_client.credentials()
        self.factory = self.model_fixture_factory

    def search(self, q: str, **params):
        return self.api_client.get(path=reverse("artist-search"), data={"q": q, **params})

    def names(self, q: str, **params) -> list[str]:
        response = self.search(q, **params)
        assert response.status_code == status.HTTP_200_OK
        return [item["name"] for item in response.data]

    def test_invalid_bearer_token_is_ignored(self):
        self.factory.create_artist("Nirvana")
        self.api_client.credentials(HTTP_AUTHORIZATION="Bearer not-a-grow-token")

        response = self.search("nirvana")

        assert response.status_code == status.HTTP_200_OK

    def test_anonymous_search_then_result_shape(self):
        artist = self.factory.create_artist(
            "Nirvana", type="group", country="GB", begin_year=1967, disambiguation="60s UK band", recording_count=3
        )

        response = self.search("nirvana")

        assert response.status_code == status.HTTP_200_OK
        (item,) = response.data
        assert item == {
            "uuid": str(artist.uuid),
            "name": "Nirvana",
            "disambiguation": "60s UK band",
            "type": "group",
            "country": "GB",
            "begin_year": 1967,
            "end_year": None,
            "matched_alias": None,
            "recording_count": 3,
        }

    def test_accent_and_case_insensitive(self):
        self.factory.create_artist("Björk")

        assert self.names("BJORK") == ["Björk"]

    def test_article_dropped_still_matches(self):
        self.factory.create_artist("The Beatles")

        assert self.names("beatles") == ["The Beatles"]

    def test_typo_tolerated(self):
        self.factory.create_artist("Radiohead")

        assert self.names("radiohed") == ["Radiohead"]

    def test_alias_match_sets_matched_alias(self):
        artist = self.factory.create_artist("Андрей Миронов")
        artist.aliases.create(name="Andrei Mironov")

        (item,) = self.search("andrei mironov").data

        assert (item["name"], item["matched_alias"]) == ("Андрей Миронов", "Andrei Mironov")

    def test_name_match_wins_over_weaker_alias_so_no_matched_alias(self):
        artist = self.factory.create_artist("Prince")
        artist.aliases.create(name="Prince Rogers Nelson")

        (item,) = self.search("prince").data

        assert item["matched_alias"] is None

    def test_exact_before_prefix_before_fuzzy(self):
        self.factory.create_artist("Nirvana Tribute Band", recording_count=900)
        self.factory.create_artist("Nirvanas", recording_count=500)
        self.factory.create_artist("Nirvana", recording_count=1)

        assert self.names("nirvana")[0] == "Nirvana"

    def test_whole_word_start_beats_partial_start_with_exact_alias(self):
        self.factory.create_artist("Queen", recording_count=1)
        self.factory.create_artist("Queen Key", recording_count=5)
        partial = self.factory.create_artist("Queens of the Stone Age", recording_count=900)
        partial.aliases.create(name="Queen")

        results = self.search("queen").data

        assert [(row["name"], row["matched_alias"]) for row in results] == [
            ("Queen", None),
            ("Queen Key", None),
            ("Queens of the Stone Age", None),
        ]

    def test_common_prefix_reads_only_the_top_popularity_bucket(self):
        Artist.objects.bulk_create(
            [Artist(_name=f"The {i}", recording_count=1) for i in range(2_000)]
            + [Artist(_name=f"The Head {i}", recording_count=5_000) for i in range(10)]
        )
        with connection.cursor() as cursor:
            cursor.execute("ANALYZE grow_artist")
        with CaptureQueriesContext(connection) as queries:
            assert all(name.startswith("The Head ") for name in self.names("the", limit=8))

        def nodes(node):
            yield node
            for child in node.get("Plans", []):
                yield from nodes(child)

        access_nodes = []
        with connection.cursor() as cursor:
            for query in queries:
                sql = query["sql"]
                if not sql.startswith("SELECT") or ('"grow_artist"' not in sql and "FROM grow_artist" not in sql):
                    continue
                cursor.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + sql)
                access_nodes.extend(
                    node for node in nodes(cursor.fetchone()[0][0]["Plan"]) if "Scan" in node["Node Type"]
                )
        assert any(node.get("Index Name") == "grow_artist_search_name_idx" for node in access_nodes)
        assert (
            sum(
                (
                    node["Actual Rows"]
                    + node.get("Rows Removed by Filter", 0)
                    + node.get("Rows Removed by Index Recheck", 0)
                )
                * node["Actual Loops"]
                for node in access_nodes
            )
            <= 50
        )

    def test_higher_popularity_bucket_first(self):
        for name, count in (("The A", 5), ("The B", 50), ("The C", 500), ("The D", 5_000)):
            self.factory.create_artist(name, recording_count=count)

        assert self.names("the", limit=3) == ["The D", "The C", "The B"]

    def test_weak_match_follows_strong_ones_when_short_of_limit(self):
        self.factory.create_artist("Radiohead", recording_count=900)
        self.factory.create_artist("Radiohed Tribute", recording_count=1)

        assert self.names("radiohed") == ["Radiohed Tribute", "Radiohead"]

    def test_weak_matches_not_read_once_limit_reached(self):
        Artist.objects.bulk_create(
            [Artist(_name=f"Radiohead {i}", recording_count=1) for i in range(2_000)]
            + [Artist(_name=f"Old Radiohed {i}", recording_count=1) for i in range(3)]
        )

        with CaptureQueriesContext(connection) as queries:
            assert len(self.names("radiohed", limit=3)) == 3

        thresholds = [q["sql"] for q in queries.captured_queries if "word_similarity_threshold" in q["sql"]]
        assert len(thresholds) == 1
        assert "'0.6'" in thresholds[0]

    def test_artist_held_by_name_not_repeated_through_alias(self):
        artist = self.factory.create_artist("Björk Band")
        artist.aliases.create(name="Björk")

        assert self.names("bjork") == ["Björk Band"]

    def test_like_wildcards_match_literally(self):
        self.factory.create_artist("100% Pure", recording_count=1)
        self.factory.create_artist("1000 Nights", recording_count=900)
        self.factory.create_artist("A_B Crew", recording_count=1)
        self.factory.create_artist("AxB Crew", recording_count=900)

        assert self.names("100%")[0] == "100% Pure"
        assert self.names("a_b")[0] == "A_B Crew"

    def test_over_budget_then_503_query_timeout(self):
        with (
            patch("grow.search.budget.STATEMENT_TIMEOUT_MS", 200),
            patch("grow.model.artist.ArtistManager.STATEMENT_TIMEOUT_MS", 200),
            patch("grow.model.artist.ArtistManager._SIMILAR", "SELECT NULL::uuid, pg_sleep(1)::text"),
        ):
            response = self.search("nirvana")

        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert response.json()["details"]["code"] == "query_timeout", response.json()

    def test_recording_count_breaks_ties(self):
        self.factory.create_artist("Genesis", disambiguation="obscure", recording_count=1)
        self.factory.create_artist("Genesis", disambiguation="the band", recording_count=50)

        results = self.search("genesis").data

        assert [r["disambiguation"] for r in results] == ["the band", "obscure"]

    def test_special_purpose_artists_excluded(self):
        for mbid in SPECIAL_PURPOSE_ARTIST_MBIDS:
            self.factory.create_artist("Various Artists", musicbrainz_artist_id=mbid)
        self.factory.create_artist("Various Artists Collective", musicbrainz_artist_id=uuid.uuid4())

        assert self.names("various artists") == ["Various Artists Collective"]

    def test_artist_deleted_during_search_is_skipped(self):
        first = self.factory.create_artist("Alpha One", recording_count=3)
        deleted = self.factory.create_artist("Alpha Two", recording_count=2)
        last = self.factory.create_artist("Alpha Three", recording_count=1)
        matches = ArtistManager._matches

        def matches_then_delete(manager, *args):
            found = matches(manager, *args)
            assert deleted.uuid in found
            Artist.objects.filter(pk=deleted.pk).delete()
            return found

        with patch.object(ArtistManager, "_matches", matches_then_delete):
            names = self.names("alpha")

        assert names == [first.name, last.name]

    def test_limit_applied(self):
        for i in range(5):
            self.factory.create_artist(f"Metallica {i}")

        assert len(self.names("metallica", limit=3)) == 3

    def test_limit_above_max_then_400(self):
        assert self.search("metallica", limit=26).status_code == status.HTTP_400_BAD_REQUEST

    def test_short_query_then_400(self):
        assert self.search("a").status_code == status.HTTP_400_BAD_REQUEST

    def test_missing_query_then_400(self):
        response = self.api_client.get(path=reverse("artist-search"))

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_no_match_then_empty(self):
        self.factory.create_artist("Radiohead")

        assert self.names("zzzzqqqq") == []

    def test_artist_matching_by_name_and_aliases_listed_once(self):
        artist = self.factory.create_artist("Prince")
        ArtistAlias.objects.create(artist=artist, name="Prince Rogers Nelson")
        ArtistAlias.objects.create(artist=artist, name="Prince and The Revolution")

        assert self.names("prince") == ["Prince"]

    def test_repeated_search_served_from_cache(self):
        self.factory.create_artist("Radiohead")
        assert self.names("radiohead") == ["Radiohead"]

        self.factory.create_artist("Radiohead Tribute")

        assert self.names("radiohead") == ["Radiohead"]

    def test_invalidating_cache_then_new_artist_found(self):
        self.factory.create_artist("Radiohead")
        assert self.names("radiohead") == ["Radiohead"]
        self.factory.create_artist("Radiohead Tribute")

        invalidate_search_cache()

        assert self.names("radiohead") == ["Radiohead", "Radiohead Tribute"]
