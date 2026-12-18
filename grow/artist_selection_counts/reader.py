"""Artist-scoped grouped counts read from the artist buckets (#857).

One artist's buckets are one index range. The restricted histogram is resolved through the policy dictionary for the
viewer's country: an unknown viewer counts every restricted song as playable, a known one only where its policy allows.
Readiness, the stored fingerprint and the routine definitions are read in the same statement. When any of them does
not match, the reader returns None and the caller aggregates the songs live: this read never fails.
"""

from uuid import UUID

from django.db import connection
from the_music_tree_genre_kit.genre_graph.models import GenreGraphNode

from grow.artist_selection_counts import sql_v1 as sql
from grow.projection.fingerprint import fingerprint_from_definitions

# Inactive nodes fold into genreless (NULL), as the live path does through the attribution's active node.
ARTIST_QUERY = f"""
WITH state AS (
    SELECT s.ready, s.fingerprint, (
        SELECT array_agg(pg_get_functiondef(to_regprocedure(f)) ORDER BY o)
        FROM unnest(%(functions)s::text[]) WITH ORDINALITY AS t(f, o)
    ) AS definitions
    FROM {sql.STATE} s WHERE s.id = 1
), grouped AS (
    SELECT CASE WHEN active.id IS NOT NULL THEN b.node_id END AS node_id,
        sum(b.catalogue)::bigint AS catalogue,
        sum(b.attemptable + coalesce((
            SELECT sum(r.value::bigint) FROM jsonb_each_text(b.restricted) r
            JOIN {sql.POLICY} p ON p.id = r.key::bigint
            WHERE NOT %(known)s OR (p.policy->>'mode' = 'allowed') = (p.policy->'countries' ? %(country)s)
        ), 0))::bigint AS playable
    FROM {sql.BASE} b
    LEFT JOIN {GenreGraphNode._meta.db_table} active ON active.id = b.node_id AND active.is_active
    WHERE b.artist_id = %(artist)s
    GROUP BY 1
)
SELECT state.ready, state.fingerprint, state.definitions, grouped.node_id, grouped.catalogue, grouped.playable
FROM (SELECT 1) AS anchor
LEFT JOIN state ON true
LEFT JOIN grouped ON true
"""


def projected_artist_exact_counts(*, artist_id: UUID, country: str | None) -> dict[int | None, tuple[int, int]] | None:
    """Per effective node (None = genreless) catalogue and playable counts of one artist, or None when the projection
    cannot be used (absent, not ready, stale or tampered). The caller falls back to the live aggregation.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            ARTIST_QUERY,
            {
                "functions": list(sql.FUNCTIONS),
                "artist": artist_id,
                "country": country,
                "known": country is not None,
            },
        )
        rows = cursor.fetchall()
    ready, stored, definitions = rows[0][:3]
    if not ready or definitions is None or None in definitions:
        return None
    if fingerprint_from_definitions(columns=sql.COLUMNS, projection=sql.PROJECTION, definitions=definitions) != stored:
        return None
    return {
        node: (int(catalogue), int(playable)) for _, _, _, node, catalogue, playable in rows if catalogue is not None
    }
