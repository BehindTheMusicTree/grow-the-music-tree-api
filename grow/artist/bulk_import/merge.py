from typing import Any

from django.conf import settings
from django.db import connection, transaction

from grow.artist.bulk_import.ArtistImportStaging import ArtistImportStaging
from grow.artist_song import projection as artist_song_projection
from grow.artist_song.rebuild import queue_artist_song_build_if_needed
from grow.bulk_import.analyze import analyze_steps
from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.bulk_import.lifecycle import execute_merge
from grow.bulk_import.progress import report_step
from grow.bulk_import.run_steps import run_steps
from grow.genre_music.source_gate import lock_catalogue_sources
from grow.model.album.Album import Album
from grow.model.artist.Artist import Artist
from grow.model.artist_alias.ArtistAlias import ArtistAlias
from grow.model.artist_link.ArtistLink import ArtistLink
from grow.model.artist_membership.ArtistMembership import ArtistMembership
from grow.model.artist_place.ArtistPlace import ArtistPlace
from grow.model.artist_song.ArtistSong import ArtistSong
from grow.model.import_run.ImportRun import ImportRun
from grow.model.song_search.SongSearch import SongSearch
from grow.search.cache import invalidate_search_cache
from grow.song_search import projection
from grow.song_search.rebuild import queue_song_search_build

TEMP_TABLES = (
    "artist_import, run_artist, membership_import, link_import, alias_import, place_import, release_group_row, "
    "release_group_import, credit_import, run_album, desired_membership, desired_link, desired_alias, "
    "desired_place, desired_album_artist, stale_artist, renamed_artist, changed_album"
)

YEAR = "(({0})::int)"

# Every JSON array is expanded once into a narrow typed table, then keyed and ANALYZEd: later steps join those, never
# the jsonb again. `artist_import` keeps the winning staging row's id to reach each array.
EXPANDED_STEPS = [
    # One row per MBID: a re-uploaded part's latest copy wins.
    (
        "artist_import",
        f"""CREATE TEMP TABLE artist_import AS
    SELECT DISTINCT ON (musicbrainz_artist_id) musicbrainz_artist_id AS mbid, id AS staging_id, data->>'name' AS name,
        data->>'type' AS type, data->>'country' AS country, {YEAR.format("data->>'begin_year'")} AS begin_year,
        {YEAR.format("data->>'end_year'")} AS end_year, (data->>'ended')::boolean AS ended,
        data->>'disambiguation' AS disambiguation, data->'image'->>'url' AS image_url,
        data->'image'->>'page_url' AS image_page_url, data->'image'->>'author' AS image_author,
        data->'image'->>'license' AS image_license, data->'image'->>'license_url' AS image_license_url,
        data->'origin'->>'name' AS origin_name, data->'origin'->>'kind' AS origin_kind,
        data->'origin'->>'source' AS origin_source, data->'origin'->>'wikidata_id' AS origin_wikidata_id,
        (data->'origin'->>'longitude')::double precision AS origin_longitude,
        (data->'origin'->>'latitude')::double precision AS origin_latitude,
        data->'origin'->>'region_id' AS origin_region_id
    FROM grow_artist_import_staging WHERE run_id = %(run)s ORDER BY musicbrainz_artist_id, part DESC""",
    ),
    ("artist_import_pkey", "ALTER TABLE artist_import ADD PRIMARY KEY (mbid)"),
    ("analyze_artist_import", "ANALYZE artist_import"),
    (
        "membership_import",
        f"""CREATE TEMP TABLE membership_import AS
    SELECT i.mbid AS group_mbid, (e->>'musicbrainz_artist_id')::uuid AS member_mbid,
        {YEAR.format("e->>'begin_year'")} AS begin_year, {YEAR.format("e->>'end_year'")} AS end_year,
        (e->>'ended')::boolean AS ended, e->'roles' AS roles
    FROM artist_import i JOIN grow_artist_import_staging s ON s.run_id = %(run)s AND s.id = i.staging_id
    CROSS JOIN jsonb_array_elements(s.data->'members') e""",
    ),
    ("analyze_membership_import", "ANALYZE membership_import"),
    (
        "link_import",
        """CREATE TEMP TABLE link_import AS
    SELECT DISTINCT i.mbid AS artist_mbid, e->>'kind' AS kind, e->>'url' AS url
    FROM artist_import i JOIN grow_artist_import_staging s ON s.run_id = %(run)s AND s.id = i.staging_id
    CROSS JOIN jsonb_array_elements(s.data->'links') e""",
    ),
    ("analyze_link_import", "ANALYZE link_import"),
    # Parts exported before aliases existed have no `aliases` key: they stage as an empty list.
    (
        "alias_import",
        """CREATE TEMP TABLE alias_import AS
    SELECT DISTINCT i.mbid AS artist_mbid, e AS name
    FROM artist_import i JOIN grow_artist_import_staging s ON s.run_id = %(run)s AND s.id = i.staging_id
    CROSS JOIN jsonb_array_elements_text(COALESCE(s.data->'aliases', '[]'::jsonb)) e""",
    ),
    ("analyze_alias_import", "ANALYZE alias_import"),
    # Parts exported before places existed have no `places` key.
    (
        "place_import",
        """CREATE TEMP TABLE place_import AS
    SELECT i.mbid AS artist_mbid, e->>'source' AS source, e->>'relationship' AS relationship, e->>'name' AS name,
        e->>'kind' AS kind, (e->>'musicbrainz_area_id')::uuid AS musicbrainz_area_id,
        e->>'wikidata_id' AS wikidata_id, (e->>'longitude')::double precision AS longitude,
        (e->>'latitude')::double precision AS latitude, e->>'region_id' AS region_id
    FROM artist_import i JOIN grow_artist_import_staging s ON s.run_id = %(run)s AND s.id = i.staging_id
    CROSS JOIN jsonb_array_elements(COALESCE(s.data->'places', '[]'::jsonb)) e""",
    ),
    ("analyze_place_import", "ANALYZE place_import"),
    (
        "release_group_row",
        """CREATE TEMP TABLE release_group_row AS
    SELECT i.mbid AS artist_mbid, (e->>'musicbrainz_release_group_id')::uuid AS mbid, e->>'title' AS title,
        e->>'primary_type' AS primary_type, e->'secondary_types' AS secondary_types, e->>'first_release_year' AS year
    FROM artist_import i JOIN grow_artist_import_staging s ON s.run_id = %(run)s AND s.id = i.staging_id
    CROSS JOIN jsonb_array_elements(s.data->'release_groups') e""",
    ),
    (
        "release_group_import",
        """CREATE TEMP TABLE release_group_import AS
    SELECT DISTINCT ON (mbid) mbid, title, primary_type, secondary_types, year FROM release_group_row ORDER BY mbid""",
    ),
    ("release_group_import_pkey", "ALTER TABLE release_group_import ADD PRIMARY KEY (mbid)"),
    ("analyze_release_group_import", "ANALYZE release_group_import"),
    (
        "credit_import",
        "CREATE TEMP TABLE credit_import AS SELECT DISTINCT mbid AS release_group_mbid, artist_mbid FROM release_group_row",
    ),
    ("drop_release_group_row", "DROP TABLE release_group_row"),
    ("analyze_credit_import", "ANALYZE credit_import"),
]

# MBIDs are resolved to uuids once, here; the diff steps join these maps.
RESOLVE_STEPS = [
    # Song search documents hold artist names: the renamed artists' songs are re-projected once the names are written.
    (
        "renamed_artist",
        """CREATE TEMP TABLE renamed_artist AS
    SELECT a.uuid FROM grow_artist a JOIN artist_import i ON a.musicbrainz_artist_id = i.mbid
    WHERE a.name IS DISTINCT FROM i.name""",
    ),
    (
        "update_artists",
        """UPDATE grow_artist a SET
        name = i.name, type = i.type, country = i.country, begin_year = i.begin_year, end_year = i.end_year,
        ended = i.ended, disambiguation = i.disambiguation, image_url = i.image_url,
        image_page_url = i.image_page_url, image_author = i.image_author, image_license = i.image_license,
        image_license_url = i.image_license_url, origin_name = i.origin_name, origin_kind = i.origin_kind,
        origin_source = i.origin_source, origin_wikidata_id = i.origin_wikidata_id,
        origin_longitude = i.origin_longitude, origin_latitude = i.origin_latitude,
        origin_region_id = i.origin_region_id, updated_on = now()
    FROM artist_import i WHERE a.musicbrainz_artist_id = i.mbid
        AND (a.name, a.type, a.country, a.begin_year, a.end_year, a.ended, a.disambiguation, a.image_url,
            a.image_page_url, a.image_author, a.image_license, a.image_license_url, a.origin_name, a.origin_kind,
            a.origin_source, a.origin_wikidata_id, a.origin_longitude, a.origin_latitude, a.origin_region_id)
        IS DISTINCT FROM
        (i.name, i.type, i.country, i.begin_year, i.end_year, i.ended, i.disambiguation, i.image_url,
            i.image_page_url, i.image_author, i.image_license, i.image_license_url, i.origin_name, i.origin_kind,
            i.origin_source, i.origin_wikidata_id, i.origin_longitude, i.origin_latitude, i.origin_region_id)""",
    ),
    (
        "upsert_song_search",
        projection.upsert(
            "SELECT ta.track_id FROM the_music_tree_genre_kit_track_artists ta"
            " JOIN renamed_artist r ON r.uuid = ta.artist_id"
        ),
    ),
    (
        "insert_artists",
        """INSERT INTO grow_artist
        (uuid, created_on, name, musicbrainz_artist_id, type, country, begin_year, end_year, ended,
        disambiguation, image_url, image_page_url, image_author, image_license, image_license_url, origin_name,
        origin_kind, origin_source, origin_wikidata_id, origin_longitude, origin_latitude, origin_region_id)
    SELECT gen_random_uuid(), now(), name, mbid, type, country, begin_year, end_year, ended, disambiguation,
        image_url, image_page_url, image_author, image_license, image_license_url, origin_name, origin_kind,
        origin_source, origin_wikidata_id, origin_longitude, origin_latitude, origin_region_id
    FROM artist_import i
    WHERE NOT EXISTS (SELECT 1 FROM grow_artist a WHERE a.musicbrainz_artist_id = i.mbid)
    ORDER BY mbid""",
    ),
    (
        "run_artist",
        """CREATE TEMP TABLE run_artist AS
    SELECT i.mbid, a.uuid FROM artist_import i JOIN grow_artist a ON a.musicbrainz_artist_id = i.mbid""",
    ),
    ("run_artist_pkey", "ALTER TABLE run_artist ADD PRIMARY KEY (mbid)"),
    ("run_artist_uuid_index", "CREATE UNIQUE INDEX ON run_artist (uuid)"),
    ("analyze_run_artist", "ANALYZE run_artist"),
    ("changed_album", "CREATE TEMP TABLE changed_album (uuid uuid)"),
    (
        "update_albums",
        """WITH updated AS (
        UPDATE grow_album a SET
            name = i.title, year = i.year, primary_type = i.primary_type, secondary_types = i.secondary_types,
            updated_on = now()
        FROM release_group_import i WHERE a.musicbrainz_release_group_id = i.mbid
            AND (a.name, a.year, a.primary_type, a.secondary_types) IS DISTINCT FROM
            (i.title, i.year, i.primary_type, i.secondary_types)
        RETURNING a.uuid, a.year IS DISTINCT FROM i.year AS year_changed
    )
    INSERT INTO changed_album SELECT uuid FROM updated""",
    ),
    # The song list's year sort key follows the album's year (the song's own first-release year wins when set).
    (
        "upsert_artist_song_albums",
        artist_song_projection.upsert(artist_song_projection.songs_of_albums("SELECT uuid FROM changed_album")),
    ),
    (
        "insert_albums",
        """INSERT INTO grow_album
        (uuid, created_on, name, year, musicbrainz_release_group_id, primary_type, secondary_types)
    SELECT gen_random_uuid(), now(), title, year, mbid, primary_type, secondary_types
    FROM release_group_import i
    WHERE NOT EXISTS (SELECT 1 FROM grow_album a WHERE a.musicbrainz_release_group_id = i.mbid)
    ORDER BY mbid""",
    ),
    (
        "run_album",
        """CREATE TEMP TABLE run_album AS
    SELECT i.mbid, a.uuid FROM release_group_import i JOIN grow_album a ON a.musicbrainz_release_group_id = i.mbid""",
    ),
    ("run_album_pkey", "ALTER TABLE run_album ADD PRIMARY KEY (mbid)"),
    ("analyze_run_album", "ANALYZE run_album"),
]

_PLACE_COLUMNS = (
    "source",
    "relationship",
    "name",
    "kind",
    "musicbrainz_area_id",
    "wikidata_id",
    "longitude",
    "latitude",
    "region_id",
)
# `p` is a stored place, `d` a desired one.
_SAME_PLACE = " AND ".join(f"p.{column} IS NOT DISTINCT FROM d.{column}" for column in _PLACE_COLUMNS)

# Child rows are diffed against the desired set, not rewritten: an unchanged re-run deletes and inserts nothing.
DIFF_STEPS = [
    (
        "desired_membership",
        """CREATE TEMP TABLE desired_membership AS
    SELECT DISTINCT g.uuid AS group_id, m.uuid AS member_id, i.begin_year, i.end_year, i.ended, i.roles
    FROM membership_import i
    JOIN run_artist g ON g.mbid = i.group_mbid
    JOIN grow_artist m ON m.musicbrainz_artist_id = i.member_mbid""",
    ),
    ("analyze_desired_membership", "ANALYZE desired_membership"),
    (
        "delete_memberships",
        """DELETE FROM grow_artist_membership m USING run_artist r
    WHERE m.group_id = r.uuid AND NOT EXISTS (
        SELECT 1 FROM desired_membership d
        WHERE d.group_id = m.group_id AND d.member_id = m.member_id
            AND d.begin_year IS NOT DISTINCT FROM m.begin_year AND d.end_year IS NOT DISTINCT FROM m.end_year
            AND d.ended IS NOT DISTINCT FROM m.ended AND d.roles IS NOT DISTINCT FROM m.roles
    )""",
    ),
    (
        "insert_memberships",
        """INSERT INTO grow_artist_membership (group_id, member_id, begin_year, end_year, ended, roles)
    SELECT d.group_id, d.member_id, d.begin_year, d.end_year, d.ended, d.roles FROM desired_membership d
    WHERE NOT EXISTS (
        SELECT 1 FROM grow_artist_membership m
        WHERE m.group_id = d.group_id AND m.member_id = d.member_id
            AND m.begin_year IS NOT DISTINCT FROM d.begin_year AND m.end_year IS NOT DISTINCT FROM d.end_year
            AND m.ended IS NOT DISTINCT FROM d.ended AND m.roles IS NOT DISTINCT FROM d.roles
    )
    ORDER BY d.group_id, d.member_id""",
    ),
    (
        "desired_link",
        """CREATE TEMP TABLE desired_link AS
    SELECT r.uuid AS artist_id, l.kind, l.url FROM link_import l JOIN run_artist r ON r.mbid = l.artist_mbid""",
    ),
    ("analyze_desired_link", "ANALYZE desired_link"),
    (
        "delete_links",
        """DELETE FROM grow_artist_link l USING run_artist r
    WHERE l.artist_id = r.uuid AND NOT EXISTS (
        SELECT 1 FROM desired_link d WHERE d.artist_id = l.artist_id AND d.kind = l.kind AND d.url = l.url
    )""",
    ),
    (
        "insert_links",
        """INSERT INTO grow_artist_link (artist_id, kind, url)
    SELECT d.artist_id, d.kind, d.url FROM desired_link d
    WHERE NOT EXISTS (
        SELECT 1 FROM grow_artist_link l WHERE l.artist_id = d.artist_id AND l.kind = d.kind AND l.url = d.url
    )
    ORDER BY d.artist_id, d.kind, d.url""",
    ),
    (
        "desired_alias",
        """CREATE TEMP TABLE desired_alias AS
    SELECT r.uuid AS artist_id, a.name FROM alias_import a JOIN run_artist r ON r.mbid = a.artist_mbid""",
    ),
    ("analyze_desired_alias", "ANALYZE desired_alias"),
    (
        "delete_aliases",
        """DELETE FROM grow_artist_alias l USING run_artist r
    WHERE l.artist_id = r.uuid AND NOT EXISTS (
        SELECT 1 FROM desired_alias d WHERE d.artist_id = l.artist_id AND d.name = l.name
    )""",
    ),
    (
        "insert_aliases",
        """INSERT INTO grow_artist_alias (artist_id, name)
    SELECT d.artist_id, d.name FROM desired_alias d
    WHERE NOT EXISTS (SELECT 1 FROM grow_artist_alias l WHERE l.artist_id = d.artist_id AND l.name = d.name)
    ORDER BY d.artist_id, d.name""",
    ),
    (
        "desired_place",
        """CREATE TEMP TABLE desired_place AS
    SELECT r.uuid AS artist_id, p.source, p.relationship, p.name, p.kind, p.musicbrainz_area_id, p.wikidata_id,
        p.longitude, p.latitude, p.region_id
    FROM place_import p JOIN run_artist r ON r.mbid = p.artist_mbid""",
    ),
    ("analyze_desired_place", "ANALYZE desired_place"),
    # Deleted before inserted: a changed place keeps its identity, which the unique constraints hold.
    (
        "delete_places",
        f"""DELETE FROM grow_artist_place p USING run_artist r
    WHERE p.artist_id = r.uuid AND NOT EXISTS (
        SELECT 1 FROM desired_place d WHERE d.artist_id = p.artist_id AND {_SAME_PLACE}
    )""",
    ),
    (
        "insert_places",
        f"""INSERT INTO grow_artist_place
        (artist_id, source, relationship, name, kind, musicbrainz_area_id, wikidata_id, longitude, latitude, region_id)
    SELECT d.artist_id, d.source, d.relationship, d.name, d.kind, d.musicbrainz_area_id, d.wikidata_id,
        d.longitude, d.latitude, d.region_id
    FROM desired_place d
    WHERE NOT EXISTS (SELECT 1 FROM grow_artist_place p WHERE p.artist_id = d.artist_id AND {_SAME_PLACE})
    ORDER BY d.artist_id, d.source, d.relationship""",
    ),
    (
        "desired_album_artist",
        """CREATE TEMP TABLE desired_album_artist AS
    SELECT al.uuid AS album_id, r.uuid AS artist_id FROM credit_import c
    JOIN run_album al ON al.mbid = c.release_group_mbid
    JOIN run_artist r ON r.mbid = c.artist_mbid""",
    ),
    ("analyze_desired_album_artist", "ANALYZE desired_album_artist"),
    (
        "delete_album_artists",
        """DELETE FROM grow_album_album_artists aa USING run_artist r, grow_album al
    WHERE aa.artist_id = r.uuid AND al.uuid = aa.album_id AND al.musicbrainz_release_group_id IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM desired_album_artist d WHERE d.album_id = aa.album_id AND d.artist_id = aa.artist_id)""",
    ),
    (
        "insert_album_artists",
        """INSERT INTO grow_album_album_artists (album_id, artist_id)
    SELECT d.album_id, d.artist_id FROM desired_album_artist d
    WHERE NOT EXISTS (
        SELECT 1 FROM grow_album_album_artists x WHERE x.album_id = d.album_id AND x.artist_id = d.artist_id
    )
    ORDER BY d.album_id, d.artist_id""",
    ),
]


def _stale_steps(delta: bool) -> list[tuple[str, str]]:
    missing = (
        "a.musicbrainz_artist_id IN (SELECT musicbrainz_id FROM grow_bulk_import_deletion WHERE run_id = %(run)s)"
        if delta
        else "NOT EXISTS (SELECT 1 FROM run_artist r WHERE r.uuid = a.uuid)"
    )
    return [
        # The artists import owns the reference artists' lifecycle: one missing from the run goes once no track or
        # hand-made (non release-group) album credits it.
        (
            "stale_artist",
            f"""CREATE TEMP TABLE stale_artist AS
    SELECT a.uuid FROM grow_artist a
    WHERE {missing}
        AND NOT EXISTS (SELECT 1 FROM the_music_tree_genre_kit_track_artists ta WHERE ta.artist_id = a.uuid)
        AND NOT EXISTS (
            SELECT 1 FROM grow_album_album_artists aa JOIN grow_album al ON al.uuid = aa.album_id
            WHERE aa.artist_id = a.uuid AND al.musicbrainz_release_group_id IS NULL
        )""",
        ),
        ("stale_artist_pkey", "ALTER TABLE stale_artist ADD PRIMARY KEY (uuid)"),
        ("analyze_stale_artist", "ANALYZE stale_artist"),
        (
            "delete_stale_group_memberships",
            "DELETE FROM grow_artist_membership m USING stale_artist s WHERE m.group_id = s.uuid",
        ),
        (
            "delete_stale_member_memberships",
            "DELETE FROM grow_artist_membership m USING stale_artist s WHERE m.member_id = s.uuid",
        ),
        ("delete_stale_links", "DELETE FROM grow_artist_link l USING stale_artist s WHERE l.artist_id = s.uuid"),
        ("delete_stale_aliases", "DELETE FROM grow_artist_alias l USING stale_artist s WHERE l.artist_id = s.uuid"),
        ("delete_stale_places", "DELETE FROM grow_artist_place p USING stale_artist s WHERE p.artist_id = s.uuid"),
        (
            "delete_stale_album_artists",
            "DELETE FROM grow_album_album_artists aa USING stale_artist s WHERE aa.artist_id = s.uuid",
        ),
        ("delete_stale_artists", "DELETE FROM grow_artist a USING stale_artist s WHERE a.uuid = s.uuid"),
        (
            "delete_orphan_albums",
            """DELETE FROM grow_album al WHERE al.musicbrainz_release_group_id IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM grow_album_album_artists aa WHERE aa.album_id = al.uuid)
        AND NOT EXISTS (SELECT 1 FROM the_music_tree_genre_kit_track t WHERE t.album_id = al.uuid)""",
        ),
    ]


# Every table the steps write, in the order they are analyzed.
WRITTEN_MODELS = (
    Artist,
    ArtistAlias,
    ArtistLink,
    ArtistMembership,
    ArtistPlace,
    Album,
    Album.album_artists.through,
    SongSearch,
    ArtistSong,
)


def merge_artist_import_run(
    run_id: int, user_id: int | None, record: bool, attempt_id: int | None = None
) -> dict[str, Any]:
    """
    Merges a committed run's staged artists in one transaction: artists upserted on MBID with their details, their
    memberships, links, aliases and release-group albums (with album artists) diffed against the run, and every artist missing
    from the run (a `delta` run: only the artists it lists) deleted once nothing credits it. Run after the songs import so
    song artists already carry their MBID.
    """
    if user_id is not None:
        # Catalogue rows have no owner: a non-null id comes from a producer that still scopes imports by user.
        raise ValueError("artist import runs are global; user_id must be None")
    live = False

    def merge() -> dict[str, Any]:
        nonlocal live
        result, live = _merge(run_id, {"run": run_id}, record)
        if settings.GROW_BACKGROUND_BACKEND == "postgres":
            if not live:
                queue_song_search_build()
            queue_artist_song_build_if_needed()
        return result

    def after_commit() -> None:
        invalidate_search_cache()
        if settings.GROW_BACKGROUND_BACKEND == "legacy":
            if not live:
                queue_song_search_build()
            queue_artist_song_build_if_needed()

    return execute_merge(run_id, attempt_id, ArtistImportStaging, merge, after_commit)


def _merge(run_id: int, params: dict, record: bool) -> tuple[dict[str, Any], bool]:
    delta = BulkImportRun.objects.get(pk=run_id).mode == BulkImportRun.Mode.DELTA
    with transaction.atomic(), connection.cursor() as cursor:
        # Serialize album-year projection writes with concurrent song updates.
        lock_catalogue_sources()
        with report_step("prepare_tables"):
            cursor.execute(f"DROP TABLE IF EXISTS {TEMP_TABLES}")
        with report_step("validate_staging"):
            cursor.execute("SELECT EXISTS (SELECT 1 FROM grow_artist_import_staging WHERE run_id = %(run)s)", params)
            if not delta and not cursor.fetchone()[0]:
                # Artists missing from the run are deleted, so an empty run would wipe every uncredited artist.
                raise ValueError(f"import run {run_id} has no staged artists")
        with report_step("lock_search_projection"):
            live = projection.lock_if_live(cursor)
            artist_song_live = artist_song_projection.lock_if_live(cursor)
        steps = [
            *EXPANDED_STEPS,
            *RESOLVE_STEPS,
            *DIFF_STEPS,
            *_stale_steps(delta),
            *analyze_steps(WRITTEN_MODELS),
        ]
        if not live:
            steps = [step for step in steps if step[0] != "upsert_song_search"]
        if not artist_song_live:
            steps = [step for step in steps if step[0] != "upsert_artist_song_albums"]
        timings = run_steps(cursor, steps, params)
        with report_step("final_count_and_tables"):
            cursor.execute("SELECT count(*) FROM run_artist")
            (imported,) = cursor.fetchone()
            cursor.execute(f"DROP TABLE IF EXISTS {TEMP_TABLES}")
        if record:
            ImportRun.objects.create(kind=ImportRun.Kind.ARTISTS, count=imported, skipped_count=0, step_timings=timings)
    return {"imported": imported, "skipped": 0, "stepTimings": timings}, live
