"""Frozen SQL shared by migration 0206, the rebuild, the song merge maintenance and the reader (#857).

One source row contributes to the bucket (artist, raw node) of each credit of its song. Its policy class is:
NULL (catalogue only: no video, an unplayable reason, or a region list that allows nothing), '{}' (always attemptable)
or the normalized restriction itself (attemptable for some viewer countries only, counted through the dictionary).
"""

from grow.genre_music.source_gate import SOURCE_LOCK_KEY

TRACK = "the_music_tree_genre_kit_track"
SONG = "grow_song"
ATTRIBUTION = "the_music_tree_genre_kit_genregraphattribution"
CREDIT = "the_music_tree_genre_kit_track_artists"
BASE = "grow_artist_selection_count"
POLICY = "grow_artist_selection_policy"
STATE = "grow_artist_selection_state"
DELTA = "artist_selection_delta"
SOURCES = {"s": SONG, "t": TRACK, "a": ATTRIBUTION, "c": CREDIT}
SOURCE_TABLES = f"{TRACK}, {SONG}, {ATTRIBUTION}, {CREDIT}"
COLUMNS = "artist_id, node_id, catalogue, attemptable, restricted"
DELTA_DEFINITION = "artist_id uuid, node_id bigint, policy jsonb, n bigint"

# Same predicate as grow/youtube_regions.py `availability` and `attemptable_sql`, classified once per source row.
CLASSIFY = """CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END"""


def source(alias=None, replacement=None, sign=1, tracks=None):
    """Signed contribution rows (artist_id, node_id, weight, policy) of the songs one alias' rows touch.

    `replacement` names a transition table in place of the alias' table; `tracks` restricts the songs to a track set.
    """
    s, t, a, c = (replacement if key == alias else table for key, table in SOURCES.items())
    scope = f" AND s.track_id IN ({tracks})" if tracks else ""
    # An attribution alone moves one song out of the NULL bucket (or back on removal). Never look up a deleted row.
    if alias == "a":
        attribution = f"""JOIN {a} a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
            CROSS JOIN LATERAL (VALUES (a.node_id, {sign}), (NULL::bigint, {-sign})) moved(node_id, weight)"""
        node, weight = "moved.node_id", "moved.weight"
    else:
        attribution = f"LEFT JOIN {a} a ON a.track_id = s.track_id AND a.dataset_id = 'grow'"
        node, weight = "a.node_id", str(sign)
    return f"""SELECT c.artist_id, {node} AS node_id, {weight} AS weight, {CLASSIFY} AS policy
        FROM {s} s JOIN {t} t ON t.uuid = s.track_id JOIN {c} c ON c.track_id = s.track_id {attribution}
        WHERE t.user_id IS NULL{scope}"""


def fine(rows):
    return f"""SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM ({rows}) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0"""


def buckets(relation):
    """Bucket rows of a `fine` relation: restricted policies are counted through the dictionary (ids as keys)."""
    return f"""SELECT f.artist_id, f.node_id, sum(f.n)::bigint AS catalogue,
        coalesce(sum(f.n) FILTER (WHERE f.policy = '{{}}'::jsonb), 0)::bigint AS attemptable,
        coalesce(jsonb_object_agg(p.id::text, f.n) FILTER (WHERE p.id IS NOT NULL), '{{}}'::jsonb) AS restricted
    FROM {relation} f LEFT JOIN {POLICY} p ON p.policy = f.policy AND f.policy <> '{{}}'::jsonb
    GROUP BY f.artist_id, f.node_id"""


# The fingerprinted definition of a full build. The rebuild reads the same buckets from a temp copy of `fine`, so the
# catalogue is scanned once and the policy dictionary is filled before the restricted ids are looked up.
PROJECTION = f"WITH fine AS MATERIALIZED ({fine(source())}) {buckets('fine')}"
FINE_TEMP = "artist_selection_fine"


# Creating the session delta lazily keeps the sources' triggers free of setup. Plpgsql bodies embed the statement;
# `finish` runs it as a DO block.
ENSURE_DELTA = f"""IF to_regclass('pg_temp.{DELTA}') IS NULL THEN
        CREATE TEMP TABLE {DELTA} ({DELTA_DEFINITION}) ON COMMIT DELETE ROWS;
    END IF;"""


def merge_fold():
    """Applies the session delta to the buckets: sums per (artist, node), then one MERGE per bucket."""
    return f"""WITH grouped AS (
            SELECT artist_id, node_id, policy, sum(n)::bigint AS n FROM pg_temp.{DELTA}
            GROUP BY artist_id, node_id, policy HAVING sum(n) <> 0
        ), changes AS (
            SELECT artist_id, node_id, sum(n)::bigint AS catalogue,
                coalesce(sum(g.n) FILTER (WHERE g.policy = '{{}}'::jsonb), 0)::bigint AS attemptable,
                coalesce(jsonb_object_agg(p.id::text, g.n) FILTER (WHERE p.id IS NOT NULL), '{{}}'::jsonb) AS restricted
            FROM grouped g LEFT JOIN {POLICY} p ON p.policy = g.policy AND g.policy <> '{{}}'::jsonb
            GROUP BY artist_id, node_id
        ) MERGE INTO {BASE} b USING changes d
            ON b.artist_id = d.artist_id AND b.node_id IS NOT DISTINCT FROM d.node_id
            WHEN MATCHED AND b.catalogue + d.catalogue = 0 THEN DELETE
            WHEN MATCHED THEN UPDATE SET catalogue = b.catalogue + d.catalogue,
                attemptable = b.attemptable + d.attemptable,
                restricted = grow_artist_selection_add(b.restricted, d.restricted)
            WHEN NOT MATCHED AND d.catalogue <> 0 THEN
                INSERT (artist_id, node_id, catalogue, attemptable, restricted)
                VALUES (d.artist_id, d.node_id, d.catalogue, d.attemptable, d.restricted)"""


def trigger(alias, event):
    name = f"grow_artist_selection_{alias}_{event.lower()}"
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
            "c": ("id", "track_id", "artist_id"),
        }[alias]
        differs = " OR ".join(f"o.{column} IS DISTINCT FROM n.{column}" for column in columns)
        unchanged = f"""IF NOT EXISTS (SELECT FROM old_rows o FULL JOIN new_rows n USING ({key})
            WHERE o.{key} IS NULL OR n.{key} IS NULL OR {differs}) THEN RETURN NULL; END IF;"""
    return f"""CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM {STATE} WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            {unchanged}
            {ENSURE_DELTA}
            INSERT INTO pg_temp.{DELTA} (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM ({fine(" UNION ALL ".join(parts))}) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $$;
        CREATE TRIGGER {name} AFTER {event} ON {SOURCES[alias]}
            REFERENCING {" ".join(refs)} FOR EACH STATEMENT EXECUTE FUNCTION {name}();"""


EVENTS = ("INSERT", "UPDATE", "DELETE")
# Only the columns each trigger reads; an UPDATE of any other column (views, titles, genres) never runs them.
# `user_id` here and in the track gate is kit-only private scoping: the projection skips owned tracks. Grow's CHECK keeps
# it NULL, so watching it costs nothing and is kept (#907).
WATCHED = {
    "s": "track_id, youtube_video_id, youtube_unplayable_reason, youtube_region_restriction",
    "t": "uuid, user_id",
    "a": "track_id, node_id, dataset_id",
    "c": "track_id, artist_id",
}
FUNCTIONS = (
    "grow_artist_selection_add(jsonb, jsonb)",
    "grow_artist_selection_gate()",
    "grow_artist_selection_apply()",
    "grow_artist_selection_begin()",
    "grow_artist_selection_reset()",
    *(f"grow_artist_selection_{alias}_{event.lower()}()" for alias in SOURCES for event in EVENTS),
)


def install():
    yield f"LOCK TABLE {SOURCE_TABLES} IN SHARE ROW EXCLUSIVE MODE NOWAIT"
    # Source writes wait for a rebuild's swap, so no trigger can write into a table the swap drops. Stop-the-world gate
    # on the shared advisory lock. Its own function, not grow_song_genre_gate: migration 0140's uninstall drops that
    # function without CASCADE, which must not depend on this projection being installed.
    yield f"""CREATE FUNCTION grow_artist_selection_gate() RETURNS trigger AS $$
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'Song genre writes require READ COMMITTED isolation';
            END IF;
            PERFORM pg_advisory_xact_lock({SOURCE_LOCK_KEY});
            RETURN NULL;
        END; $$ LANGUAGE plpgsql"""
    yield f"""CREATE TRIGGER grow_artist_selection_gate BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON {CREDIT}
        FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_gate()"""
    yield f"""CREATE TRIGGER grow_artist_selection_gate BEFORE INSERT OR DELETE OR UPDATE OF user_id OR TRUNCATE ON {TRACK}
        FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_gate()"""
    yield f"""CREATE TRIGGER grow_artist_selection_gate BEFORE INSERT OR DELETE OR TRUNCATE ON {SONG}
        FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_gate()"""
    yield """CREATE FUNCTION grow_artist_selection_add(a jsonb, b jsonb) RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
        SELECT coalesce(jsonb_object_agg(key, total) FILTER (WHERE total <> 0), '{}'::jsonb)
        FROM (
            SELECT key, sum(value::bigint) AS total
            FROM (SELECT * FROM jsonb_each_text(a) UNION ALL SELECT * FROM jsonb_each_text(b)) e
            GROUP BY key
        ) t $$"""
    yield f"""CREATE FUNCTION grow_artist_selection_apply() RETURNS void LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO {POLICY} (policy)
                SELECT DISTINCT policy FROM pg_temp.{DELTA} WHERE policy IS NOT NULL AND policy <> '{{}}'::jsonb
                ON CONFLICT DO NOTHING;
            {merge_fold()};
            DELETE FROM pg_temp.{DELTA};
        END; $$"""
    # The gate comes first: a statement that began during a rebuild reads the readiness the rebuild published, not the one
    # before its swap. The statement-level gate trigger runs after this one (names sort so).
    yield f"""CREATE FUNCTION grow_artist_selection_begin() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE active text := nullif(current_setting('grow.artist_selection_source', true), '');
        BEGIN
            PERFORM pg_advisory_xact_lock({SOURCE_LOCK_KEY});
            IF NOT EXISTS (SELECT FROM {STATE} WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF active IS NOT NULL AND active <> TG_RELID::text THEN
                RAISE EXCEPTION 'Change only one artist selection source per SQL statement';
            END IF;
            PERFORM set_config('grow.artist_selection_source', TG_RELID::text, true);
            RETURN NULL;
        END; $$"""
    yield f"""CREATE FUNCTION grow_artist_selection_reset() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN DELETE FROM {STATE}; RETURN NULL; END; $$"""
    for alias, table in SOURCES.items():
        yield f"""CREATE TRIGGER grow_artist_selection_begin BEFORE INSERT OR DELETE OR UPDATE OF {WATCHED[alias]}
            ON {table} FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_begin()"""
        yield f"""CREATE TRIGGER grow_artist_selection_reset AFTER TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_reset()"""
        for event in EVENTS:
            # The update trigger's transition tables only exist for the watched columns.
            yield trigger(alias, event)


def uninstall():
    # DROP TRIGGER would upgrade locks and queue behind a slow reader; take the locks without waiting instead.
    yield f"LOCK TABLE {SOURCE_TABLES}, {BASE}, {POLICY}, {STATE} IN ACCESS EXCLUSIVE MODE NOWAIT"
    yield f"DROP TRIGGER grow_artist_selection_gate ON {CREDIT}"
    yield f"DROP TRIGGER grow_artist_selection_gate ON {TRACK}"
    yield f"DROP TRIGGER grow_artist_selection_gate ON {SONG}"
    for alias, table in SOURCES.items():
        yield f"DROP TRIGGER grow_artist_selection_begin ON {table}"
        yield f"DROP TRIGGER grow_artist_selection_reset ON {table}"
        for event in EVENTS:
            yield f"DROP TRIGGER grow_artist_selection_{alias}_{event.lower()} ON {table}"
    for function in reversed(FUNCTIONS):
        yield f"DROP FUNCTION {function}"
