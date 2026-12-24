"""Frozen SQL shared by migration 0204, the initial build and import maintenance."""

TRACK = "the_music_tree_genre_kit_track"
SONG = "grow_song"
ATTRIBUTION = "the_music_tree_genre_kit_genregraphattribution"
BASE = "grow_genre_selection_count"
ADJUSTMENT = "grow_genre_selection_adjustment"
STATE = "grow_genre_selection_state"
SOURCES = {"s": SONG, "t": TRACK, "a": ATTRIBUTION}
COLUMNS = "node_id, country, catalogue, unknown_playable, default_playable, adjustment"
RECORD = "node_id bigint, country text, catalogue bigint, unknown_playable bigint, default_playable bigint, adjustment bigint"


def source(alias=None, replacement=None, sign=1):
    s, t, a = (replacement if key == alias else table for key, table in SOURCES.items())
    # An attribution alone moves one song out of NULL (or back on removal). Never look up the deleted attribution.
    if alias == "a":
        attribution = f"""JOIN {a} a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
            CROSS JOIN LATERAL (VALUES (a.node_id, {sign}), (NULL, {-sign})) moved(node_id, weight)"""
        node, weight = "moved.node_id", "moved.weight"
    else:
        attribution = f"LEFT JOIN {a} a ON a.track_id = s.track_id AND a.dataset_id = 'grow'"
        node, weight = "a.node_id", str(sign)
    return f"""SELECT s.track_id, {node} AS node_id, {weight} AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{{}}'::jsonb) END AS policy
        FROM {s} s JOIN {t} t ON t.uuid = s.track_id {attribution} WHERE t.user_id IS NULL"""


def aggregate(rows):
    # Collapse identical policies before expanding the exceptional countries, never one call per song on a full build.
    return f"""WITH policies AS MATERIALIZED (
        SELECT node_id, policy, sum(weight)::bigint AS n FROM ({rows}) r
        GROUP BY node_id, policy HAVING sum(weight) <> 0
    ), buckets AS (
        SELECT node_id, NULL::text AS country, sum(n)::bigint AS catalogue,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND NOT coalesce(
                policy->>'mode' = 'allowed' AND policy->'countries' = '[]'::jsonb, false)), 0)::bigint AS unknown_playable,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND policy->>'mode' IS DISTINCT FROM 'allowed'), 0)::bigint
                AS default_playable, 0::bigint AS adjustment
        FROM policies GROUP BY node_id
        UNION ALL
        SELECT node_id, code, 0, 0, 0, sum(CASE policy->>'mode' WHEN 'allowed' THEN n ELSE -n END)::bigint
        FROM policies CROSS JOIN LATERAL (
            SELECT DISTINCT code FROM jsonb_array_elements_text(policy->'countries') codes(code)
        ) countries WHERE policy->>'mode' IN ('allowed', 'blocked') GROUP BY node_id, code
    ) SELECT {COLUMNS} FROM buckets
        WHERE (catalogue, unknown_playable, default_playable, adjustment) <> (0, 0, 0, 0)"""


PROJECTION = aggregate(source())


def merge(table, fields, *, unassigned):
    # Split NULL out so both branches can use the unique index, including on large country batches.
    country = table == ADJUSTMENT
    key = "node_id, country" if country else "node_id"
    match = "b.node_id IS NULL" if unassigned else "b.node_id = d.node_id"
    if country:
        match += " AND b.country = d.country"
    sums = [f"b.{field} + d.{field}" for field in fields]
    return f"""MERGE INTO {table} b USING (
        SELECT * FROM jsonb_to_recordset(changes) AS delta({RECORD})
        WHERE country IS {"NOT " if country else ""}NULL AND node_id IS {"" if unassigned else "NOT "}NULL
        ORDER BY {key}
    ) d ON {match}
    WHEN MATCHED AND {" AND ".join(f"{value} = 0" for value in sums)} THEN DELETE
    WHEN MATCHED THEN UPDATE SET {", ".join(f"{k} = {v}" for k, v in zip(fields, sums, strict=True))}
    WHEN NOT MATCHED THEN INSERT ({key}, {", ".join(fields)})
        VALUES (d.node_id, {"d.country, " if country else ""}{", ".join("d." + field for field in fields)});"""


def trigger(alias, event):
    name = f"grow_selection_{alias}_{event.lower()}"
    parts, refs = [], []
    if event != "INSERT":
        parts.append(source(alias, "old_rows", -1))
        refs.append("OLD TABLE AS old_rows")
    if event != "DELETE":
        parts.append(source(alias, "new_rows"))
        refs.append("NEW TABLE AS new_rows")
    unchanged = ""
    if event == "UPDATE":
        key, *columns = {
            "s": ("track_id", "youtube_video_id", "youtube_unplayable_reason", "youtube_region_restriction"),
            "t": ("uuid", "user_id"),
            "a": ("id", "track_id", "node_id", "dataset_id"),
        }[alias]
        differs = " OR ".join(f"o.{column} IS DISTINCT FROM n.{column}" for column in columns)
        unchanged = f"""IF NOT EXISTS (SELECT FROM old_rows o FULL JOIN new_rows n USING ({key})
            WHERE o.{key} IS NULL OR n.{key} IS NULL OR {differs}) THEN RETURN NULL; END IF;"""
    return f"""CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (SELECT FROM {STATE} WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF current_setting('grow.selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.selection_source', '', true);
            END IF;
            {unchanged}
            PERFORM grow_selection_apply(jsonb_agg(to_jsonb(d))) FROM ({aggregate(" UNION ALL ".join(parts))}) d;
            RETURN NULL;
        END; $$;
        CREATE TRIGGER {name} AFTER {event} ON {SOURCES[alias]}
            REFERENCING {" ".join(refs)} FOR EACH STATEMENT EXECUTE FUNCTION {name}();"""


EVENTS = ("INSERT", "UPDATE", "DELETE")
FUNCTIONS = (
    "grow_selection_apply(jsonb)",
    "grow_selection_reset()",
    "grow_selection_begin()",
    *(f"grow_selection_{alias}_{event.lower()}()" for alias in SOURCES for event in EVENTS),
)


SOURCE_TABLES = f"{TRACK}, {SONG}, {ATTRIBUTION}"


def install():
    yield f"LOCK TABLE {SOURCE_TABLES} IN SHARE ROW EXCLUSIVE MODE NOWAIT"
    # A data-modifying CTE can mutate both sides of a join before either AFTER STATEMENT trigger runs. Its transition
    # tables cannot recover the old join. Reject it instead of silently double-counting; separate statements are safe.
    yield f"""CREATE FUNCTION grow_selection_begin() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE active text := nullif(current_setting('grow.selection_source', true), '');
        BEGIN
            IF NOT EXISTS (SELECT FROM {STATE} WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF active IS NOT NULL AND active <> TG_RELID::text THEN
                RAISE EXCEPTION 'Change only one selection source per SQL statement';
            END IF;
            PERFORM set_config('grow.selection_source', TG_RELID::text, true);
            RETURN NULL;
        END; $$"""
    yield f"""CREATE TRIGGER grow_selection_gate BEFORE UPDATE OF youtube_video_id, youtube_unplayable_reason,
        youtube_region_restriction ON {SONG} FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_gate()"""
    statements = [
        merge(table, columns, unassigned=unassigned)
        for table, columns in (
            (BASE, ("catalogue", "unknown_playable", "default_playable")),
            (ADJUSTMENT, ("adjustment",)),
        )
        for unassigned in (False, True)
    ]
    yield f"""CREATE FUNCTION grow_selection_apply(changes jsonb) RETURNS void STRICT LANGUAGE plpgsql AS $$
        BEGIN {" ".join(statements)} END; $$"""
    yield f"""CREATE FUNCTION grow_selection_reset() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM {STATE}; DELETE FROM {BASE}; DELETE FROM {ADJUSTMENT}; RETURN NULL;
        END; $$"""
    for alias, table in SOURCES.items():
        # `user_id` is kit-only private scoping: the projection skips owned tracks. Grow's CHECK keeps it NULL (#907).
        columns = {
            "s": "track_id, youtube_video_id, youtube_unplayable_reason, youtube_region_restriction",
            "t": "uuid, user_id",
            "a": "track_id, node_id, dataset_id",
        }[alias]
        yield f"""CREATE TRIGGER selection_source_begin BEFORE INSERT OR DELETE OR UPDATE OF {columns} ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_begin()"""
        yield f"""CREATE TRIGGER grow_selection_reset AFTER TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_reset()"""
        for event in EVENTS:
            yield trigger(alias, event)


def uninstall():
    # DROP TRIGGER and DROP TABLE would otherwise upgrade locks and queue new reads behind a slow existing reader.
    yield f"LOCK TABLE {SOURCE_TABLES}, {BASE}, {ADJUSTMENT}, {STATE} IN ACCESS EXCLUSIVE MODE NOWAIT"
    yield f"DROP TRIGGER grow_selection_gate ON {SONG}"
    for alias, table in SOURCES.items():
        yield f"DROP TRIGGER selection_source_begin ON {table}"
        yield f"DROP TRIGGER grow_selection_reset ON {table}"
        for event in EVENTS:
            yield f"DROP TRIGGER grow_selection_{alias}_{event.lower()} ON {table}"
    for function in reversed(FUNCTIONS):
        yield f"DROP FUNCTION {function}"
