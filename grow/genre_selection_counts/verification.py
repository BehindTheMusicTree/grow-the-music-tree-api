"""Independent check against the viewer predicate, not the incremental contribution formula."""

from grow.genre_selection_counts import sql_v1 as sql
from grow.genre_selection_counts.projection import current_fingerprint, serial_scan
from grow.youtube_regions import attemptable_sql


def _viewer(country_expression: str) -> str:
    predicate, _ = attemptable_sql("XX")
    return predicate.replace("%(country)s", country_expression)


# XX cannot occur in a normalized policy. It represents any known country not in that policy. Evaluate the original
# predicate again for each distinct exception, after grouping identical inputs so the check does not expand all songs.
CHECK = f"""WITH policies AS MATERIALIZED (
    SELECT a.node_id, s.youtube_region_restriction,
        CASE WHEN s.youtube_video_id IS NOT NULL THEN 'video' END AS youtube_video_id,
        CASE WHEN s.youtube_unplayable_reason IS NOT NULL THEN 'reason' END AS youtube_unplayable_reason,
        count(*) AS n
    FROM {sql.TRACK} t JOIN {sql.SONG} s ON s.track_id = t.uuid
    LEFT JOIN {sql.ATTRIBUTION} a ON a.track_id = t.uuid AND a.dataset_id = 'grow'
    WHERE t.user_id IS NULL GROUP BY 1, 2, 3, 4
), expected AS (
    SELECT s.node_id, NULL::text AS country, sum(n) AS catalogue,
        coalesce(sum(n) FILTER (WHERE {attemptable_sql(None)[0]}), 0) AS unknown_playable,
        coalesce(sum(n) FILTER (WHERE {_viewer("'XX'")}), 0) AS default_playable, 0 AS adjustment
    FROM policies s GROUP BY s.node_id
    UNION ALL
    SELECT node_id, code, 0, 0, 0, sum(n * (({_viewer("code")})::int - ({_viewer("'XX'")})::int))
    FROM policies s CROSS JOIN LATERAL (
        SELECT DISTINCT code FROM jsonb_array_elements_text(s.youtube_region_restriction->'countries') codes(code)
    ) countries GROUP BY node_id, code
), actual AS (
    SELECT node_id, NULL::text AS country, catalogue, unknown_playable, default_playable, 0 AS adjustment FROM {sql.BASE}
    UNION ALL SELECT node_id, country, 0, 0, 0, adjustment FROM {sql.ADJUSTMENT}
), nonzero AS (
    SELECT * FROM expected WHERE country IS NULL OR adjustment <> 0
), differences AS (
    (SELECT * FROM nonzero EXCEPT SELECT * FROM actual)
    UNION ALL (SELECT * FROM actual EXCEPT SELECT * FROM nonzero)
) SELECT count(*) OVER (), {sql.COLUMNS} FROM differences ORDER BY node_id, country LIMIT 5"""


def check() -> tuple[bool, str]:
    with serial_scan() as cursor:
        digest = current_fingerprint(cursor)
        cursor.execute(f"""SELECT state.ready, state.fingerprint, now() - state.rebuilt_on, audit.*
            FROM (VALUES (1)) singleton(id) LEFT JOIN {sql.STATE} state USING (id)
            LEFT JOIN ({CHECK}) audit ON true""")
        rows = cursor.fetchall()
    ready, stored, age, differences = rows[0][:4]
    current = bool(ready and stored == digest)
    samples = [row[4:] for row in rows if row[3]]
    return current and not differences, (
        f"current={current} fingerprint={stored} age={age} differing_rows={differences or 0} samples={samples}"
    )
