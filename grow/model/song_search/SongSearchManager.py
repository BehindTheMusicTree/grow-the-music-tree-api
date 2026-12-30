from __future__ import annotations

import re
import time
import uuid
from collections.abc import Callable, Iterable
from enum import StrEnum
from typing import TYPE_CHECKING

from django.db import connection, models, transaction
from rest_framework.exceptions import APIException

from grow.search.cache import SearchCache, invalidate_search_cache
from grow.song_search.projection import DRIFT, QUERY_TOKENS_MAX, TABLE, delete, upsert, words
from grow.youtube_regions import attemptable_sql

if TYPE_CHECKING:
    from grow.model.song.Song import Song
    from grow.model.song_search.SongSearch import SongSearch

# Budget of a search's matching, shared by its tiers.
STATEMENT_TIMEOUT_MS = 3000


# Cap the advantage of popularity across tiers, not within a tier. A strong exact title can then
# beat even the best possible prefix without reading the prefix's (potentially huge) result set.
RANK_CAP = 2000
TIER_BONUSES = (700, 200, 0)
_POSSESSIVE = re.compile(r"(?<=\w)['\u2019]s\b", re.IGNORECASE)
WORD_MATCH = "document @@ to_tsquery('simple', %(tsquery)s)"
TITLE_PREFIX_MATCH = 'title_key COLLATE "C" LIKE %(prefix)s'
TIER_MATCHES = (
    'title_key COLLATE "C" = %(folded)s',
    TITLE_PREFIX_MATCH,
    WORD_MATCH,
)

# The best ranked songs, indexed apart (`grow_song_search_top_gin`, migration 0234: the predicates must match). The word
# tier reads a word's matches among them first: a rare word has few, which makes reading all its matches cheap, while a
# word with more than the bound has enough of them to walk the rank index.
TOP_RANK_MIN = 1500
TOP_BAND = f"(playable OR rank_score >= {TOP_RANK_MIN})"
BAND_MATCHES_MAX = 2000
# A common word or title start has enough matches among the very best ranked songs (about 13,000), while Postgres may
# read the band for such a word with a sequential scan that takes seconds. So both tiers look there first, through
# indexes of those songs only (`grow_song_search_head_*`, migration 0249: the predicates must match). Fetching the best
# ranked rows and filtering them afterwards reads a page per row, which on a cold cache alone exceeds the timeout.
HEAD_RANK_MIN = 2200
# A title start with low-ranked songs only is sorted after reading its title range, because walking the rank index for it
# reads most of the table. Above this many titles, the range itself is too slow to read and the rank index is walked.
TITLE_MATCHES_MAX = 100_000
# Without it, the bitmap scans of the word tier read cold heap pages one by one. Left alone where the server has it at 0,
# the only value platforms without `posix_fadvise` (macOS) accept.
IO_CONCURRENCY = 200

_COLUMNS = "track_id, rank_score, has_genre, playable"
_ORDER = "ORDER BY rank_score DESC, track_id"


class GenreFilter(StrEnum):
    ANY = "any"
    WITH = "with"
    WITHOUT = "without"


class SongSearchUnavailable(APIException):
    """The projection hasn't been built yet: `rebuild_song_search` never ran."""

    status_code = 503
    default_detail = "Song search is not available yet"
    default_code = "search_unavailable"


class SongSearchManager(models.Manager["SongSearch"]):
    def search(
        self,
        query: str,
        limit: int,
        genre: GenreFilter = GenreFilter.ANY,
        playable: bool | None = None,
        country: str | None = None,
    ) -> list[Song]:
        """
        Match word prefixes in any order, with a bonus for exact titles and title prefixes. Postgres-only.
        Within a tier, rank is monotone, so its first `limit` rows suffice even after deduplication.
        """
        from grow.model.song.Song import Song

        with transaction.atomic(), connection.cursor() as cursor:
            # The timeout turns a pathological query into the 503 `query_timeout` instead of a stuck worker.
            deadline = time.monotonic() + STATEMENT_TIMEOUT_MS / 1000
            cursor.execute(
                f"""SELECT set_config('statement_timeout', %s, true),
                    CASE WHEN current_setting('effective_io_concurrency') <> '0'
                        THEN set_config('effective_io_concurrency', %s, true) END,
                    coalesce((SELECT ready FROM grow_song_search_state WHERE id = 1), false), {words("%s")}, {words("%s")}""",
                [str(STATEMENT_TIMEOUT_MS), str(IO_CONCURRENCY), query, _POSSESSIVE.sub("", query)],
            )
            *_, ready, folded, word_query = cursor.fetchone()
            if not ready:
                raise SongSearchUnavailable
            # Keep literal title matching, but don't require a separate s:* for the artist in “Muse's …”.
            tokens = word_query.split()[:QUERY_TOKENS_MAX]
            if not tokens:
                return []
            filters, probe, params = self._filters(genre, playable, country)
            params.update(
                folded=folded,
                # `words` leaves only letters, digits and spaces, so no LIKE wildcard needs escaping.
                prefix=folded + "%",
                tsquery=" & ".join(f"'{token}':*" for token in tokens),
                limit=limit,
            )
            statements = 0

            def run(sql: str) -> list[tuple]:
                nonlocal statements
                if statements:
                    # 0 would disable the timeout, so an exhausted budget leaves 1 ms.
                    remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
                    cursor.execute("SELECT set_config('statement_timeout', %s, true)", [str(remaining_ms)])
                statements += 1
                cursor.execute(sql, params)
                return cursor.fetchall()

            found: dict[uuid.UUID, tuple[int, int, int, uuid.UUID]] = {}
            track_ids: list[uuid.UUID] = []

            def holds_at_least(score: int) -> bool:
                """Whether `limit` songs are held and none scores under `score`: no lower scoring one can enter."""
                return len(track_ids) == limit and -found[track_ids[-1]][0] >= score

            def merge(rows: list[tuple], bonus: int) -> None:
                nonlocal track_ids
                for track_id, rank in rows:
                    score = min(rank, RANK_CAP) + bonus
                    found.setdefault(track_id, (-score, -bonus, -rank, track_id))
                track_ids = sorted(found, key=found.__getitem__)[:limit]

            for match, bonus in zip(TIER_MATCHES, TIER_BONUSES, strict=True):
                if holds_at_least(RANK_CAP + bonus):
                    break
                if match == TITLE_PREFIX_MATCH:
                    merge(self._title_prefix_matches(run, filters, probe, params, playable), bonus)
                elif match == WORD_MATCH:
                    rows, complete = self._word_matches(run, filters, probe, params, playable)
                    merge(rows, bonus)
                    # What the band did not show ranks under TOP_RANK_MIN, and word matches get no bonus.
                    if not complete and not holds_at_least(TOP_RANK_MIN + bonus):
                        merge(self._all_word_matches(run, filters, probe, params), bonus)
                else:
                    merge(run(self._sorted(f"SELECT {_COLUMNS} FROM {TABLE} WHERE {match}", filters, probe)), bonus)
            if statements > 1:
                # The song fetch is not part of the match budget: don't leave it what remained before the last read.
                cursor.execute("SELECT set_config('statement_timeout', %s, true)", [str(STATEMENT_TIMEOUT_MS)])
            songs = Song.objects.select_related("membership_genre").prefetch_related("artists").in_bulk(track_ids)
        return [songs[track_id] for track_id in track_ids if track_id in songs]

    def _word_matches(
        self,
        run: Callable[[str], list[tuple]],
        filters: str,
        probe: str,
        params: dict,
        playable: bool | None,
    ) -> tuple[list[tuple], bool]:
        """
        The best `limit` songs holding every word, and whether these are complete. When not, they are the best ones
        ranked at least TOP_RANK_MIN, and `_all_word_matches` reads the rest. Postgres cannot estimate how many songs
        match a prefix, and walking the rank index for a word with few of them, or with only low-ranked ones, reads the
        whole table.
        """
        matches = self._head_matches(run, WORD_MATCH, filters, probe, params)
        if len(matches) >= params["limit"]:
            return matches, True
        # Playable songs only need the playable part of the band, and have then read all their matches.
        band = "playable" if playable else TOP_BAND
        params["band_bound"] = BAND_MATCHES_MAX + 1
        # Below TOP_RANK_MIN, songs outside the band may outrank the playable ones inside it.
        floor = "" if playable else f" AND rank_score >= {TOP_RANK_MIN}"
        best = self._sorted("SELECT * FROM band", floor + filters, probe)
        rows = run(
            f"WITH band AS MATERIALIZED (SELECT {_COLUMNS} FROM {TABLE} WHERE {WORD_MATCH} AND {band}"
            " LIMIT %(band_bound)s)"
            f" SELECT NULL::uuid, count(*) FROM band UNION ALL SELECT found.track_id, found.rank_score FROM ({best}) found"
        )
        band_size = next(count for track_id, count in rows if track_id is None)
        if band_size > BAND_MATCHES_MAX:
            # Postgres may walk the rank index or sort a GIN read (the partial one, with `playable`): either way the
            # probe stops at `limit`.
            return run(self._sorted(f"SELECT {_COLUMNS} FROM {TABLE} WHERE {WORD_MATCH}", filters, probe)), True
        matches = [row for row in rows if row[0] is not None]
        return matches, bool(playable) or len(matches) >= params["limit"]

    def _all_word_matches(
        self, run: Callable[[str], list[tuple]], filters: str, probe: str, params: dict
    ) -> list[tuple]:
        """The best `limit` songs holding every word, from all of its matches."""
        every = self._sorted("SELECT * FROM matches", filters, probe)
        return run(f"WITH matches AS MATERIALIZED (SELECT {_COLUMNS} FROM {TABLE} WHERE {WORD_MATCH}) {every}")

    def _title_prefix_matches(
        self,
        run: Callable[[str], list[tuple]],
        filters: str,
        probe: str,
        params: dict,
        playable: bool | None,
    ) -> list[tuple]:
        """The best `limit` songs whose title starts with the query."""
        matches = self._head_matches(run, TITLE_PREFIX_MATCH, filters, probe, params)
        if len(matches) >= params["limit"]:
            return matches
        # Selects nothing more than the filters read, so the title indexes can answer alone.
        columns = "track_id, rank_score" + (", has_genre" if "has_genre" in filters else "")
        source = f"SELECT {columns} FROM {TABLE} WHERE {TITLE_PREFIX_MATCH}"
        if playable:
            source = f"SELECT {columns}, true AS playable FROM {TABLE} WHERE {TITLE_PREFIX_MATCH} AND playable"
        params["title_bound"] = TITLE_MATCHES_MAX + 1
        # Materialized so that the sort cannot be traded for a walk of the rank index.
        best = self._sorted("SELECT * FROM titles", filters, probe)
        rows = run(
            f"WITH titles AS MATERIALIZED ({source} LIMIT %(title_bound)s)"
            f" SELECT NULL::uuid, count(*) FROM titles UNION ALL SELECT found.track_id, found.rank_score FROM ({best}) found"
        )
        if next(count for track_id, count in rows if track_id is None) > TITLE_MATCHES_MAX:
            return run(self._sorted(f"SELECT {_COLUMNS} FROM {TABLE} WHERE {TITLE_PREFIX_MATCH}", filters, probe))
        return [row for row in rows if row[0] is not None]

    def _head_matches(
        self,
        run: Callable[[str], list[tuple]],
        match: str,
        filters: str,
        probe: str,
        params: dict,
    ) -> list[tuple]:
        """
        The matches among the best ranked songs. `limit` of them are the best matches: every other song ranks lower.
        """
        # A literal threshold, so the planner can prove the partial indexes' predicate. Materialized so that the sort
        # cannot be traded for a walk of the rank index.
        head = f"SELECT {_COLUMNS} FROM {TABLE} WHERE {match} AND rank_score >= {HEAD_RANK_MIN}"
        best = self._sorted("SELECT * FROM head", filters, probe)
        return run(f"WITH head AS MATERIALIZED ({head}) {best}")

    @staticmethod
    def _sorted(source: str, conditions: str, probe: str) -> str:
        """
        The first `limit` rows of `source` (a SELECT with a WHERE clause or none) by rank. The `playable` probe of
        `grow_song` runs on the sorted rows, so it stops at `limit` instead of probing every match before the sort.
        """
        where = f"{source}{conditions}" if " WHERE " in source else f"{source} WHERE true{conditions}"
        outer = f" WHERE {probe.format(row='ranked')}" if probe else ""
        return f"SELECT track_id, rank_score FROM ({where} {_ORDER} OFFSET 0) ranked{outer} LIMIT %(limit)s"

    @staticmethod
    def _filters(genre: GenreFilter, playable: bool | None, country: str | None = None) -> tuple[str, str, dict]:
        """The conditions on projection columns, the `grow_song` probe (a `{row}` template) and their parameters."""
        filters, probe, params = "", "", {}
        if genre == GenreFilter.WITH:
            filters += " AND has_genre"
        elif genre == GenreFilter.WITHOUT:
            filters += " AND NOT has_genre"
        if playable is not None:
            predicate, region_params = attemptable_sql(country)
            if playable:
                # Attemptable implies the projection's region-independent `playable`, which the indexes can use.
                filters += " AND playable"
            probe = f"(SELECT ({predicate}) FROM grow_song s WHERE s.track_id = {{row}}.track_id) = %(playable)s"
            params.update(region_params)
            params["playable"] = playable
        return filters, probe, params

    def refresh(self, track_ids: Iterable[uuid.UUID]) -> None:
        """Re-derives the given songs' rows after an ORM write; songs that no longer exist lose theirs."""
        ids = list(track_ids)
        if not ids:
            return
        transaction.on_commit(lambda: invalidate_search_cache(SearchCache.SONGS))
        with connection.cursor() as cursor:
            cursor.execute(upsert("SELECT unnest(%(ids)s::uuid[])"), {"ids": ids})
            cursor.execute(
                delete(
                    "SELECT id FROM unnest(%(ids)s::uuid[]) id"
                    " WHERE NOT EXISTS (SELECT 1 FROM grow_song s WHERE s.track_id = id)"
                ),
                {"ids": ids},
            )

    def drift(self) -> dict[str, int]:
        """Rows missing from, orphaned in, or stale in the projection compared with the source tables."""
        with connection.cursor() as cursor:
            cursor.execute(DRIFT)
            missing, orphaned, stale = cursor.fetchone()
        return {"missing": missing, "orphaned": orphaned, "stale": stale}
