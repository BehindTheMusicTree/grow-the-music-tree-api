"""
One keyset page of a large selection, read in the order of `grow_song_order`: each song met on the way is tested for
membership and playability until the page is full, so the cost follows the page, not the genre's size.
"""

import uuid
from collections.abc import Callable

from django.db import connection
from django.db.models import BooleanField, ExpressionWrapper, OuterRef, Q, QuerySet, Subquery
from django.db.models.lookups import GreaterThan, LessThanOrEqual

from grow.model.song.Song import Song
from grow.model.song_order.SongOrder import SongOrder
from grow.model.song_order.SongOrderState import SongOrderState
from grow.song_order.keys import TITLE_INDEX_MAX_BYTES, title_bytes
from grow.song_order.projection import TABLE
from grow.song_order.rebuild import current_fingerprint
from grow.view.pagination.song_cursor import SongCursor
from grow.youtube_regions import attemptable, with_region_status

TITLE = "title"


def ready() -> bool:
    """Call inside the read snapshot."""
    with connection.cursor() as cursor:
        fingerprint = current_fingerprint(cursor)
    return (
        SongOrderState.objects.filter(pk=1, ready=True, fingerprint=fingerprint).exists()
        # A rebuild swaps in a table whose rows an older snapshot cannot see. This read also locks the table it
        # resolves to, so it stays the same until the page is read.
        and SongOrder.objects.exists()
    )


def _eligible(rows: QuerySet, playable: bool, country: str | None) -> QuerySet:
    # A scalar subquery, like the membership probe: not a join the planner could reorder ahead of the index.
    song = with_region_status(Song.objects.filter(pk=OuterRef("song_id")), country).values(
        eligible=ExpressionWrapper(attemptable(country), output_field=BooleanField())
    )
    return rows.alias(eligible=Subquery(song)).filter(eligible=playable)


def _after(rows: QuerySet, column: str, cursor: SongCursor, *, descending: bool, inclusive: bool) -> QuerySet:
    comparison = ("<" if descending else ">") + ("=" if inclusive else "")
    return rows.extra(
        where=[f"({TABLE}.{column}, {TABLE}.song_id) {comparison} (%s, %s)"], params=[cursor.key, cursor.song_id]
    )


Read = Callable[[int], QuerySet]


def _title_reads(rows: QuerySet, cursor: SongCursor | None, *, descending: bool, inclusive: bool) -> list[Read]:
    sign = "-" if descending else ""
    order = (f"{sign}title", f"{sign}song_id")
    if cursor:
        rows = _after(rows, TITLE, cursor, descending=descending, inclusive=inclusive)
    # Titles too long for the title index have their own, and are few enough to sort.
    indexed, long = (
        rows.filter(Q(lookup(title_bytes(), TITLE_INDEX_MAX_BYTES))).values_list("song_id", TITLE).order_by(*order)
        for lookup in (LessThanOrEqual, GreaterThan)
    )
    return [lambda limit: indexed[:limit].union(long[:limit], all=True).order_by(*order)[:limit]]


def _year_reads(rows: QuerySet, cursor: SongCursor | None, *, descending: bool, inclusive: bool) -> list[Read]:
    """Dated songs, then those without a year: two ordered scans of the index."""
    sign = "-" if descending else ""
    reads: list[Read] = []
    if cursor is None or cursor.key is not None:
        dated = rows.filter(album_year__isnull=False)
        if cursor:
            dated = _after(dated, "album_year", cursor, descending=descending, inclusive=inclusive)
        dated = dated.order_by(f"{sign}album_year", f"{sign}song_id").values_list("song_id", "album_year")
        reads.append(lambda limit: dated[:limit])
    undated = rows.filter(album_year__isnull=True)
    if cursor and cursor.key is None:
        lookup = ("lt" if descending else "gt") + ("e" if inclusive else "")
        undated = undated.filter(**{f"song_id__{lookup}": cursor.song_id})
    undated = undated.order_by(f"{sign}song_id").values_list("song_id", "album_year")
    reads.append(lambda limit: undated[:limit])
    return reads


def reads(
    restrict: Callable[[QuerySet], QuerySet],
    ordering: str,
    cursor: SongCursor | None,
    *,
    inclusive: bool,
    playable: bool | None,
    country: str | None,
) -> list[Read]:
    """The statements of a page, in order: each gives up to `limit` rows (song id, sort key), and the next one is only
    needed while the page is short."""
    rows = restrict(SongOrder.objects.all())
    if playable is not None:
        rows = _eligible(rows, playable, country)
    build = _title_reads if ordering.lstrip("-") == TITLE else _year_reads
    return build(rows, cursor, descending=ordering.startswith("-"), inclusive=inclusive)


def page(
    restrict: Callable[[QuerySet], QuerySet],
    ordering: str,
    cursor: SongCursor | None,
    size: int,
    *,
    inclusive: bool,
    playable: bool | None,
    country: str | None,
) -> list[tuple[uuid.UUID, str | int | None]]:
    """Up to `size` rows of the selection after (or from, if `inclusive`) `cursor`, as (song id, sort key)."""
    found: list[tuple[uuid.UUID, str | int | None]] = []
    for read in reads(restrict, ordering, cursor, inclusive=inclusive, playable=playable, country=country):
        found += read(size - len(found))
        if len(found) == size:
            break
    return found
