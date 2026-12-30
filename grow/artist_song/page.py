"""
One keyset page of an artist's songs, read from `grow_artist_song`. Each ordering is a single index range scan whatever
the artist's size or the page's depth, because the sort keys live in the table and its two indexes carry the order:
`title` -> (artist_id, title, song_id), `-albumYear` -> (artist_id, album_year DESC NULLS LAST, song_id DESC).
"""

import uuid

from django.contrib.postgres.expressions import ArraySubquery
from django.db.models import BooleanField, Count, Exists, ExpressionWrapper, F, IntegerField, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce

from grow.artist_song.rebuild import ready_state
from grow.model.artist_song.ArtistSong import ArtistSong
from grow.view.pagination.song_cursor import ARTIST_DEFAULT_ORDERING, SongCursor
from grow.youtube_regions import RegionBlocked

TITLE = "title"
ALBUM_YEAR_DESC = "-albumYear"
ORDERINGS = (TITLE, ALBUM_YEAR_DESC)
DEFAULT_ORDERING = ARTIST_DEFAULT_ORDERING
_TABLE = ArtistSong._meta.db_table


def _title_rows(rows: QuerySet, cursor: SongCursor | None, inclusive: bool) -> QuerySet:
    if cursor is None:
        return rows
    after = ">=" if inclusive else ">"
    return rows.extra(
        where=[f"({_TABLE}.title, {_TABLE}.song_id) {after} (%s, %s)"],
        params=[cursor.key, cursor.song_id],
    )


def _dated_rows(rows: QuerySet, cursor: SongCursor | None, inclusive: bool) -> QuerySet:
    """The dated part of `-albumYear` from `cursor` on; empty once the cursor is in the undated tail."""
    if cursor and cursor.key is None:
        return rows.none()
    dated = rows.filter(album_year__isnull=False)
    if cursor is None:
        return dated
    after = "<=" if inclusive else "<"
    return dated.extra(
        where=[f"({_TABLE}.album_year, {_TABLE}.song_id) {after} (%s, %s)"],
        params=[cursor.key, cursor.song_id],
    )


def _undated_rows(rows: QuerySet, cursor: SongCursor | None, inclusive: bool) -> QuerySet:
    undated = rows.filter(album_year__isnull=True)
    if cursor and cursor.key is None:
        return undated.filter(**{"song_id__lte" if inclusive else "song_id__lt": cursor.song_id})
    return undated


def anchor(artist_id: uuid.UUID, ordering: str, song_id: uuid.UUID) -> SongCursor | None:
    """The cursor of `song_id`'s own row, or None if the artist isn't credited on it."""
    column = TITLE if ordering == TITLE else "album_year"
    keys = list(ArtistSong.objects.filter(artist_id=artist_id, song_id=song_id).values_list(column, flat=True)[:1])
    return SongCursor(ordering, keys[0], song_id) if keys else None


def numbered(
    artist_id: uuid.UUID,
    ordering: str,
    *,
    country: str | None,
    playable: bool | None,
    playable_first: bool,
    start: SongCursor | None,
) -> QuerySet:
    """
    The artist's song ids in the order of the numbered song list, filtered as its `playable`, and from `start`
    (included) on; `LookupError` if `start` is filtered out. A full sort of the artist's rows, which are contiguous.
    """
    rows = ArtistSong.objects.filter(artist_id=artist_id)
    if playable is not None or playable_first:
        rows = rows.alias(region_blocked=RegionBlocked(country, "playback_policy"))
        attemptable = Q(playback_policy__isnull=False, region_blocked=False)
        if playable is not None:
            rows = rows.filter(attemptable if playable else ~attemptable)
    order: list = [TITLE, "song_id"]
    if ordering == ALBUM_YEAR_DESC:
        order = [F("album_year").desc(nulls_last=True), "-song_id"]
    if playable_first:
        order.insert(0, ExpressionWrapper(attemptable, output_field=BooleanField()).desc())
    if start is not None:
        if not rows.filter(song_id=start.song_id).exists():
            raise LookupError(start.song_id)
        if ordering == TITLE:
            # Not `_title_rows`: its raw SQL names the table, which `NumberedSongIds` aliases in a subquery. The first
            # bound alone gives the index its range.
            rows = rows.filter(Q(title__gte=start.key), Q(title__gt=start.key) | Q(song_id__gte=start.song_id))
        elif start.key is None:
            rows = _undated_rows(rows, start, True)
        else:
            rows = rows.filter(
                Q(album_year__lt=start.key)
                | Q(album_year=start.key, song_id__lte=start.song_id)
                | Q(album_year__isnull=True)
            )
    return rows.order_by(*order).values_list("song_id", flat=True)


def is_served(artist_id: uuid.UUID, *, playback: bool) -> bool:
    """Whether numbered pages of the artist can be read here. An outdated table has no usable playback policy until it
    is rebuilt, and a rebuild swaps the table, which is then empty to a request whose snapshot is older."""
    return ready_state(current=playback).filter(Exists(ArtistSong.objects.filter(artist_id=artist_id))).exists()


class NumberedSongIds:
    """
    The song ids of `numbered` rows as the object list of a paginator: the requested `window` and the total are read
    with the projection's state in one statement, instead of one round trip each.
    """

    def __init__(self, rows: QuerySet, total: int | None, window: slice, song_ids: list[uuid.UUID]):
        self._rows = rows
        self._total = total
        self._window = window
        self._song_ids = song_ids

    @classmethod
    def read(
        cls, artist_id: uuid.UUID, rows: QuerySet, window: slice, *, with_total: bool, playback: bool
    ) -> NumberedSongIds | None:
        """None when `is_served` is false; Postgres then runs none of the subqueries on an unusable projection."""
        states = ready_state(current=playback).filter(Exists(ArtistSong.objects.filter(artist_id=artist_id)))
        values = {"song_ids": ArraySubquery(rows[window])}
        if with_total:
            total = rows.order_by().values("artist_id").annotate(total=Count("*")).values("total")
            values["total"] = Coalesce(Subquery(total, output_field=IntegerField()), 0)
        found = states.values(**values).first()
        # Django compiles an empty window to NULL.
        return cls(rows, found.get("total"), window, found["song_ids"] or []) if found else None

    def count(self) -> int:
        return self._rows.count() if self._total is None else self._total

    def __getitem__(self, page: slice) -> list[uuid.UUID]:
        if self._window.start <= page.start and page.stop <= self._window.stop:
            return self._song_ids[page.start - self._window.start : page.stop - self._window.start]
        # The last page, whose position is only known once the total is.
        return list(self._rows[page])


def count(artist_id: uuid.UUID, ordering: str, start: SongCursor | None) -> int:
    """The artist's songs, from `start` (included) on."""
    rows = ArtistSong.objects.filter(artist_id=artist_id)
    if start is None:
        return rows.count()
    if ordering == TITLE:
        return _title_rows(rows, start, True).count()
    return _dated_rows(rows, start, True).count() + _undated_rows(rows, start, True).count()


def page(
    artist_id: uuid.UUID, ordering: str, cursor: SongCursor | None, size: int, *, inclusive: bool = False
) -> list[tuple[uuid.UUID, SongCursor]]:
    """Up to `size` rows after (or from, if `inclusive`) `cursor`, as (song id, cursor of that row), in `ordering`."""
    rows = ArtistSong.objects.filter(artist_id=artist_id)
    if ordering == TITLE:
        found = _title_rows(rows, cursor, inclusive).order_by(TITLE, "song_id").values_list("song_id", TITLE)[:size]
        return [(song_id, SongCursor(ordering, title, song_id)) for song_id, title in found]
    # Descending year, years-less songs last, song id descending inside a year: a row comparison can't express the NULLS
    # LAST boundary, so the dated rows and the undated tail are two ordered scans, the second only if the first runs short.
    # The dated scan spells out NULLS LAST: a bare DESC means NULLS FIRST on Postgres, which the index doesn't carry, so
    # the planner would read all the artist's dated rows and sort them instead of walking the index.
    dated = _dated_rows(rows, cursor, inclusive).order_by(F("album_year").desc(nulls_last=True), "-song_id")
    found: list[tuple[uuid.UUID, SongCursor]] = [
        (song_id, SongCursor(ordering, year, song_id))
        for song_id, year in dated.values_list("song_id", "album_year")[:size]
    ]
    if len(found) < size:
        undated = _undated_rows(rows, cursor, inclusive).order_by("-song_id")
        found += [
            (song_id, SongCursor(ordering, None, song_id))
            for song_id in undated.values_list("song_id", flat=True)[: size - len(found)]
        ]
    return found
