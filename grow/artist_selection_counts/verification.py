"""Independent check of the artist buckets against the viewer predicate, not the incremental contribution formula.

For every (artist, node) bucket and every viewer that can differ inside it (an unknown viewer, `XX` for any country
outside all policies, and each country named by the bucket's policies), the expected playable count comes from
`attemptable_sql` on the raw songs. The stored playable count is the reader's formula over the stored bucket.
"""

import re

from grow.artist_selection_counts import sql_v1 as sql
from grow.artist_selection_counts.projection import current_fingerprint
from grow.genre_selection_counts.projection import serial_scan
from grow.youtube_regions import attemptable_sql

UNKNOWN = "-"  # Never a country: normalized codes are two uppercase letters.


def _attemptable(country_expression: str | None) -> str:
    """The viewer predicate over the `policies` CTE (alias p), not the raw song row."""
    predicate, _ = attemptable_sql("XX" if country_expression is not None else None)
    if country_expression is not None:
        predicate = predicate.replace("%(country)s", country_expression)
    return re.sub(r"\bs\.", "p.", predicate)


CHECK = f"""WITH policies AS MATERIALIZED (
    SELECT c.artist_id, a.node_id, s.youtube_region_restriction,
        CASE WHEN s.youtube_video_id IS NOT NULL THEN 'video' END AS youtube_video_id,
        CASE WHEN s.youtube_unplayable_reason IS NOT NULL THEN 'reason' END AS youtube_unplayable_reason,
        count(*) AS n
    FROM {sql.CREDIT} c JOIN {sql.SONG} s ON s.track_id = c.track_id JOIN {sql.TRACK} t ON t.uuid = s.track_id
    LEFT JOIN {sql.ATTRIBUTION} a ON a.track_id = c.track_id AND a.dataset_id = 'grow'
    WHERE t.user_id IS NULL GROUP BY 1, 2, 3, 4, 5
), keys AS (
    SELECT artist_id, node_id FROM policies UNION SELECT artist_id, node_id FROM {sql.BASE}
), codes AS (
    SELECT DISTINCT p.artist_id, p.node_id, code FROM policies p
    CROSS JOIN LATERAL jsonb_array_elements_text(p.youtube_region_restriction->'countries') code
    UNION
    SELECT DISTINCT b.artist_id, b.node_id, code FROM {sql.BASE} b
    JOIN jsonb_each_text(b.restricted) r ON true JOIN {sql.POLICY} d ON d.id = r.key::bigint
    CROSS JOIN LATERAL jsonb_array_elements_text(d.policy->'countries') code
), viewers AS (
    SELECT artist_id, node_id, '{UNKNOWN}'::text AS viewer FROM keys
    UNION ALL SELECT artist_id, node_id, 'XX' FROM keys
    UNION ALL SELECT artist_id, node_id, code FROM codes
), expected AS (
    SELECT k.artist_id, k.node_id, '{UNKNOWN}'::text AS viewer, coalesce(sum(p.n), 0)::bigint AS catalogue,
        coalesce(sum(p.n) FILTER (WHERE {_attemptable(None)}), 0)::bigint AS playable
    FROM keys k LEFT JOIN policies p ON p.artist_id = k.artist_id AND p.node_id IS NOT DISTINCT FROM k.node_id
    GROUP BY 1, 2
    UNION ALL
    SELECT v.artist_id, v.node_id, v.viewer, coalesce(sum(p.n), 0)::bigint,
        coalesce(sum(p.n) FILTER (WHERE {_attemptable("v.viewer")}), 0)::bigint
    FROM viewers v LEFT JOIN policies p ON p.artist_id = v.artist_id AND p.node_id IS NOT DISTINCT FROM v.node_id
    WHERE v.viewer <> '{UNKNOWN}'
    GROUP BY 1, 2, 3
), stored AS (
    SELECT b.artist_id, b.node_id, v.viewer, b.catalogue::bigint AS catalogue,
        (b.attemptable + coalesce((
            SELECT sum(r.value::bigint) FROM jsonb_each_text(b.restricted) r
            JOIN {sql.POLICY} d ON d.id = r.key::bigint
            WHERE v.viewer = '{UNKNOWN}' OR (d.policy->>'mode' = 'allowed') = (d.policy->'countries' ? v.viewer)
        ), 0))::bigint AS playable
    FROM {sql.BASE} b JOIN viewers v ON v.artist_id = b.artist_id AND v.node_id IS NOT DISTINCT FROM b.node_id
), differences AS (
    SELECT coalesce(e.artist_id, s.artist_id) AS artist_id, coalesce(e.node_id, s.node_id) AS node_id,
        coalesce(e.viewer, s.viewer) AS viewer, e.catalogue AS expected_catalogue, s.catalogue AS stored_catalogue,
        e.playable AS expected_playable, s.playable AS stored_playable
    FROM expected e FULL JOIN stored s ON e.artist_id = s.artist_id
        AND coalesce(e.node_id, -1) = coalesce(s.node_id, -1) AND e.viewer = s.viewer
    WHERE e.catalogue IS DISTINCT FROM s.catalogue OR e.playable IS DISTINCT FROM s.playable
)
SELECT count(*) OVER (), artist_id, node_id, viewer, expected_catalogue, stored_catalogue, expected_playable,
    stored_playable
FROM differences ORDER BY artist_id, node_id, viewer LIMIT 5"""


def check() -> tuple[bool, str]:
    with serial_scan() as cursor:
        digest = current_fingerprint(cursor)
        cursor.execute(f"""SELECT state.ready, state.fingerprint, now() - state.rebuilt_on, audit.*
            FROM (VALUES (1)) singleton(id) LEFT JOIN {sql.STATE} state USING (id)
            LEFT JOIN ({CHECK}) audit ON true""")
        rows = cursor.fetchall()
    ready, stored, age = rows[0][:3]
    differences = rows[0][3]
    samples = [row[4:] for row in rows if row[3]]
    current = bool(ready and stored == digest)
    return current and not differences, (
        f"current={current} fingerprint={stored} age={age} differing_rows={differences or 0} samples={samples}"
    )
