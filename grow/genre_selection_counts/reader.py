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


# Same adjustment arithmetic as EXACT_QUERY, restricted to one selection before aggregation. Inactive nodes fold into
# genreless, so a node selection matches the effective node and the genreless selection matches its NULL bucket.
# The state row rides in the same statement, so a no-artist request reads the projection once for both.
SCOPED_QUERY = f"""
WITH state AS (
    SELECT s.ready, s.fingerprint, (
        SELECT array_agg(pg_get_functiondef(to_regprocedure(f)) ORDER BY o)
        FROM unnest(%(functions)s::text[]) WITH ORDINALITY AS t(f, o)
    ) AS definitions
    FROM {sql.STATE} s WHERE s.id = 1
), adjusted AS (
    SELECT node_id, adjustment FROM {sql.ADJUSTMENT} WHERE country = %(country)s
), genreless_adjustment AS (
    SELECT coalesce(sum(adjustment), 0) AS adjustment FROM adjusted WHERE node_id IS NULL
)
SELECT state.ready, state.fingerprint, state.definitions, scoped.catalogue, scoped.playable
FROM (SELECT 1) AS anchor
LEFT JOIN state ON true
CROSS JOIN (
    SELECT coalesce(sum(b.catalogue), 0) AS catalogue,
           coalesce(sum(CASE WHEN %(known)s
                             THEN b.default_playable + CASE WHEN b.node_id IS NULL THEN g.adjustment
                                                            ELSE coalesce(a.adjustment, 0) END
                             ELSE b.unknown_playable END), 0) AS playable
    FROM {sql.BASE} b
    CROSS JOIN genreless_adjustment g
    LEFT JOIN {GenreGraphNode._meta.db_table} active ON active.id = b.node_id AND active.is_active
    LEFT JOIN adjusted a ON a.node_id = b.node_id
    WHERE (%(genreless)s AND active.id IS NULL)
       OR (NOT %(genreless)s AND active.id = ANY(%(nodes)s::bigint[]))
) scoped
"""


def _require_built(cursor) -> None:
    cursor.execute(STATE_QUERY, [list(sql.FUNCTIONS)])
    _require_ready(cursor.fetchone())


def _require_ready(row) -> None:
    """Fail closed unless the row (ready, stored fingerprint, routine definitions) matches the deployed projection."""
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


def projected_selection_counts(*, node_ids: set[int] | None, country: str | None) -> tuple[int, int]:
    """Catalogue and playable counts of one selection. None is effective genreless; an empty set selects nothing.

    The projection must be built even for an empty selection: an unbuilt projection is a 503, never a zero.
    Call inside the graph read snapshot.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            SCOPED_QUERY,
            {
                "functions": list(sql.FUNCTIONS),
                "nodes": sorted(node_ids or ()),
                "genreless": node_ids is None,
                "country": country,
                "known": country is not None,
            },
        )
        row = cursor.fetchone()
        _require_ready(row[:3])
        return int(row[3]), int(row[4])
