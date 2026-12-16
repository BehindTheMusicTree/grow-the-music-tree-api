"""Exact global grouped counts read from the maintained buckets (#827).

A bucket is raw attribution node (or NULL). Active nodes keep their id; every other bucket folds into the genreless
total. Known viewers add their signed country adjustment to the default playable count; unknown viewers use the
unknown playable count.
"""

from django.db import connection
from rest_framework.exceptions import APIException
from the_music_tree_genre_kit.genre_graph.models import GenreGraphNode

from grow.genre_selection_counts import sql_v1 as sql
from grow.projection.fingerprint import fingerprint_from_definitions


class GenreSelectionCountsUnavailable(APIException):
    """The projection is not built, or its stored definition is not the deployed one (rebuild_genre_selection_counts)."""

    status_code = 503
    default_detail = "Genre selection counts are not available yet"
    default_code = "genre_selection_counts_unavailable"


# One query reads readiness, the stored fingerprint and every routine definition, so a request pays a single round trip.
STATE_QUERY = f"""
SELECT s.ready, s.fingerprint, (
    SELECT array_agg(pg_get_functiondef(to_regprocedure(f)) ORDER BY o)
    FROM unnest(%s::text[]) WITH ORDINALITY AS t(f, o)
)
FROM {sql.STATE} s WHERE s.id = 1
"""

EXACT_QUERY = f"""
WITH adjusted AS (
    SELECT node_id, adjustment FROM {sql.ADJUSTMENT} WHERE country = %(country)s
), genreless_adjustment AS (
    SELECT coalesce(sum(adjustment), 0) AS adjustment FROM adjusted WHERE node_id IS NULL
)
SELECT CASE WHEN active.id IS NOT NULL THEN b.node_id END AS effective_node,
       sum(b.catalogue),
       sum(CASE WHEN %(known)s
                THEN b.default_playable + CASE WHEN b.node_id IS NULL THEN g.adjustment
                                               ELSE coalesce(a.adjustment, 0) END
                ELSE b.unknown_playable END)
FROM {sql.BASE} b
CROSS JOIN genreless_adjustment g
LEFT JOIN {GenreGraphNode._meta.db_table} active ON active.id = b.node_id AND active.is_active
LEFT JOIN adjusted a ON a.node_id = b.node_id
GROUP BY 1
"""


def _require_built(cursor) -> None:
    cursor.execute(STATE_QUERY, [list(sql.FUNCTIONS)])
    row = cursor.fetchone()
    if row is None or not row[0]:
        raise GenreSelectionCountsUnavailable
    _, stored, definitions = row
    # A missing routine reads as NULL: the stored table then cannot match the deployed definition.
    if (
        None in definitions
        or fingerprint_from_definitions(columns=sql.COLUMNS, projection=sql.PROJECTION, definitions=definitions)
        != stored
    ):
        raise GenreSelectionCountsUnavailable


def projected_exact_counts(*, country: str | None) -> dict[int | None, tuple[int, int]]:
    """Catalogue and playable counts per effective node (None = genreless). Call inside the graph read snapshot."""
    with connection.cursor() as cursor:
        _require_built(cursor)
        cursor.execute(EXACT_QUERY, {"country": country, "known": country is not None})
        return {node: (int(catalogue), int(playable)) for node, catalogue, playable in cursor.fetchall()}
