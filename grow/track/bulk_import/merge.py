from contextlib import ExitStack
from time import perf_counter
from typing import Any

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks
from the_music_tree_genre_kit.genre_graph.models import (
    GenreGraphAssignmentState,
    GenreGraphAttribution,
    GenreGraphAttributionEvidence,
    GenreGraphAttributionRevision,
    GenreGraphEvidence,
)
from the_music_tree_genre_kit.track.Track import Track

from grow.artist_song import projection as artist_song_projection
from grow.artist_song.rebuild import queue_artist_song_build_if_needed
from grow.bulk_import.analyze import analyze_steps
from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.bulk_import.lifecycle import execute_merge
from grow.bulk_import.manifests import StagedPartsChanged
from grow.bulk_import.progress import report_step
from grow.bulk_import.run_steps import run_steps
from grow.genre_graph.service import DATASET_KEY
from grow.genre_music.source_gate import lock_catalogue_sources
from grow.model.artist.Artist import Artist
from grow.model.artist_song.ArtistSong import ArtistSong
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from grow.model.import_run.ImportRun import ImportRun
from grow.model.playlist.children.criteria.CriteriaPlaylist import CriteriaPlaylist
from grow.model.playlist.GenreCatalogueCount import GenreCatalogueCount
from grow.model.playlist.GenreMembershipCount import GenreMembershipCount
from grow.model.song.Song import Song
from grow.model.song_search.SongSearch import SongSearch
from grow.search.cache import invalidate_search_cache
from grow.song_search import projection
from grow.song_search.rebuild import queue_song_search_build
from grow.track.bulk_import.assignment_publication import assignment_write_transaction, publish_assignments
from grow.track.bulk_import.contract import persisted_metadata, require_complete_run
from grow.track.bulk_import.SongAssignmentStaging import SongAssignmentStaging
from grow.track.bulk_import.SongImportStaging import SongImportStaging

SKIP_VIEWS_COUNT_SONG_UPDATE = "grow.skip_views_count_song_update"
SONG_GENRE_UNCHANGED = "grow.song_genre_unchanged"

TEMP_TABLES = "song_import, changed_song, views_delta, genre_playlist, genreless_playlist, track_change, desired_rel, new_rel, touched_playlist, stale, desired_artist, current_artist, count_artist"

# One song per MBID (a re-uploaded part's latest copy wins), matched to the owner's track by MBID, else a legacy
# MBID-less track adopted by video id (one song per video), else a new track id.
SONG_IMPORT = """
CREATE TEMP TABLE song_import AS
WITH staged AS (
    SELECT DISTINCT ON (musicbrainz_recording_id)
        musicbrainz_recording_id AS mbid, title, artist, artist_musicbrainz_id AS artist_mbid, youtube_video_id,
        youtube_unplayable_reason, youtube_view_count, youtube_region_restriction, genre_name, genre_wikidata_id, first_release_year, recording_count
    FROM grow_song_import_staging WHERE run_id = %(run)s
    ORDER BY musicbrainz_recording_id, part DESC
), matched AS (
    -- Flat outer joins let the planner hash the staged songs instead of every owner track.
    SELECT s.*, t.uuid AS track_id, CASE WHEN t.uuid IS NOT NULL THEN y.is_manually_edited END AS is_manually_edited
    FROM staged s
    LEFT JOIN grow_song y ON y.musicbrainz_recording_id = s.mbid
    LEFT JOIN the_music_tree_genre_kit_track t ON t.uuid = y.track_id AND t.user_id IS NOT DISTINCT FROM %(user)s
), legacy AS (
    SELECT DISTINCT ON (y.youtube_video_id) y.track_id, y.youtube_video_id, y.is_manually_edited
    FROM grow_song y JOIN the_music_tree_genre_kit_track t ON t.uuid = y.track_id
    WHERE t.user_id IS NOT DISTINCT FROM %(user)s AND y.musicbrainz_recording_id IS NULL AND y.youtube_video_id IS NOT NULL
    ORDER BY y.youtube_video_id, y.track_id
), candidate AS (
    SELECT DISTINCT ON (youtube_video_id) mbid, youtube_video_id FROM matched
    WHERE track_id IS NULL AND youtube_video_id IS NOT NULL ORDER BY youtube_video_id, mbid
), adopted AS (
    SELECT c.mbid, l.track_id, l.is_manually_edited FROM candidate c JOIN legacy l USING (youtube_video_id)
), genre_by_qid AS (
    -- A QID imported in both trees resolves to its global genre.
    SELECT DISTINCT ON (g.wikidata_id) g.wikidata_id, c.uuid
    FROM grow_criteria c JOIN grow_genre g ON g.criteria_ptr_id = c.uuid
    WHERE g.wikidata_id IS NOT NULL AND c.user_id IS NOT DISTINCT FROM %(user)s
    ORDER BY g.wikidata_id, c.tree_name <> 'global', c.uuid
)
SELECT m.mbid, m.title, m.artist, m.artist_mbid, CASE WHEN COALESCE(m.is_manually_edited, a.is_manually_edited, false) THEN locked.youtube_video_id ELSE m.youtube_video_id END AS youtube_video_id,
    CASE WHEN COALESCE(m.is_manually_edited, a.is_manually_edited, false) THEN locked.youtube_unplayable_reason ELSE m.youtube_unplayable_reason END AS youtube_unplayable_reason,
    CASE WHEN COALESCE(m.is_manually_edited, a.is_manually_edited, false) AND locked.youtube_video_id IS DISTINCT FROM m.youtube_video_id THEN locked.youtube_view_count ELSE m.youtube_view_count END AS youtube_view_count,
    CASE WHEN COALESCE(m.is_manually_edited, a.is_manually_edited, false) AND locked.youtube_video_id IS DISTINCT FROM m.youtube_video_id THEN locked.youtube_region_restriction ELSE m.youtube_region_restriction END AS youtube_region_restriction,
    m.genre_name, m.genre_wikidata_id, m.first_release_year, m.recording_count, {genre} AS genre_id,
    {assigned} AS assigned,
    COALESCE(m.track_id, a.track_id, gen_random_uuid()) AS track_id,
    m.track_id IS NULL AND a.track_id IS NULL AS is_new,
    a.track_id IS NOT NULL AS is_adopted,
    COALESCE(m.is_manually_edited, a.is_manually_edited, false) AS is_locked
FROM matched m
LEFT JOIN adopted a USING (mbid)
LEFT JOIN grow_song locked ON locked.track_id = COALESCE(m.track_id, a.track_id)
{genre_joins}
"""
# A reviewed run's genre is its staged assignment's: the active reference node's mapped genre. Publication rejects
# duplicate rows and multi-genre sets before commit; DISTINCT ON only keeps song_import at one row per MBID until then.
SEMANTIC_GENRE = {
    "genre": "sa.genre_id",
    "assigned": "COALESCE(sa.assigned, false)",
    "genre_joins": f"""LEFT JOIN (
    SELECT DISTINCT ON (a.musicbrainz_recording_id) a.musicbrainz_recording_id AS mbid,
        a.assignments <> '{{}}'::jsonb AS assigned, gc.uuid AS genre_id
    FROM grow_song_assignment_staging a
    LEFT JOIN LATERAL jsonb_object_keys(a.assignments) k(identity) ON true
    LEFT JOIN (the_music_tree_genre_kit_genregraphnode gn JOIN grow_criteria gc ON gc.graph_node_id = gn.id)
        ON gn.dataset_id = '{DATASET_KEY}' AND gn.is_active AND gn.identity = k.identity
    WHERE a.run_id = %(run)s
    ORDER BY a.musicbrainz_recording_id, a.part DESC, k.identity
) sa ON sa.mbid = m.mbid""",
}

# RFC 9562 uuidv7, which Postgres only ships from 18: the unix-ms timestamp over a v4's first 6 bytes, version 4 → 7.
UUID7 = """encode(set_bit(set_bit(overlay(uuid_send(gen_random_uuid())
        placing substring(int8send(floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint) FROM 3) FROM 1 FOR 6),
        52, 1), 53, 1), 'hex')::uuid"""

# Same predicate as TrackManager._is_playable: only playable songs belong to playlists.
PLAYABLE = "{0}.youtube_video_id IS NOT NULL AND {0}.youtube_unplayable_reason IS NULL"

# A full run deletes every unlocked owner track missing from it; a delta run only the ones it lists.
STALE_TRACKS = """CREATE TEMP TABLE stale AS
    SELECT y.track_id FROM grow_song y JOIN the_music_tree_genre_kit_track t ON t.uuid = y.track_id
    WHERE t.user_id IS NOT DISTINCT FROM %(user)s AND NOT y.is_manually_edited
        AND {missing}"""
MISSING_FROM_FULL_RUN = "NOT EXISTS (SELECT 1 FROM song_import s WHERE s.track_id = y.track_id)"
LISTED_IN_DELTA_RUN = """y.musicbrainz_recording_id IN (
            SELECT musicbrainz_id FROM grow_bulk_import_deletion WHERE run_id = %(run)s)"""

# Everything after this works on the songs that need a write; the rest of the run only counts toward `stale`. A song
# whose credit isn't exactly its one MBID artist is kept and flagged `artist_changed`: the artist steps resolve it
# (legacy names, extra credits). Unflagged songs skip them: an MBID is unique, so they would re-sync to the same artist.
# The stored genre, playability and view count are carried along (`stored_*`, null-filled for songs without a row) so
# the capture steps below don't look the same two tables up again.
CHANGED_SONG = f"""CREATE TEMP TABLE changed_song AS
    SELECT s.*, s.artist_mbid IS NULL OR c.artist_mbid IS DISTINCT FROM s.artist_mbid::text AS artist_changed,
        t.uuid IS NOT NULL AND y.track_id IS NOT NULL AS is_stored, {{stored_genre}} AS stored_genre_id,
        {PLAYABLE.format("y")} AS stored_playable, y.youtube_view_count AS stored_view_count
    FROM song_import s
    LEFT JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id
    LEFT JOIN grow_song y ON y.track_id = s.track_id
    {{stored_genre_join}}
    LEFT JOIN (
        SELECT ta.track_id, min(a.musicbrainz_artist_id::text) AS artist_mbid
        FROM the_music_tree_genre_kit_track_artists ta JOIN grow_artist a ON a.uuid = ta.artist_id
        {{run_tracks}}
        GROUP BY ta.track_id HAVING count(*) = 1
    ) c ON c.track_id = s.track_id
    WHERE s.is_new OR s.is_adopted OR t.uuid IS NULL OR y.track_id IS NULL
        OR t.title IS DISTINCT FROM s.title
        OR (NOT s.is_locked AND {{stored_genre}} IS DISTINCT FROM s.genre_id)
        OR y.youtube_video_id IS DISTINCT FROM s.youtube_video_id
        OR y.youtube_unplayable_reason IS DISTINCT FROM s.youtube_unplayable_reason
        OR y.youtube_region_restriction IS DISTINCT FROM s.youtube_region_restriction
        OR y.youtube_view_count IS DISTINCT FROM s.youtube_view_count
        OR y.first_release_year IS DISTINCT FROM s.first_release_year
        OR y.recording_count IS DISTINCT FROM s.recording_count
        OR s.artist_mbid IS NULL OR c.artist_mbid IS DISTINCT FROM s.artist_mbid::text"""
# A delta run groups only its own tracks' artists (minutes saved on every daily run). A full run holds every track, and
# the same filter there turns the sorted aggregate into a hash aggregate that spills to disk: 580 s became 720 s on 32M.
DELTA_RUN_TRACKS = "WHERE ta.track_id IN (SELECT track_id FROM song_import)"
# The song's stored effective genre is the materialised column.
SEMANTIC_STORED_GENRE = {"stored_genre": "y.genre_id", "stored_genre_join": ""}

STEPS = [
    ("analyze_changed_song", "ANALYZE changed_song"),
    (
        "adopt_legacy_tracks",
        """UPDATE grow_song y SET musicbrainz_recording_id = s.mbid
    FROM changed_song s WHERE y.track_id = s.track_id AND s.is_adopted""",
    ),
    # Playlist membership changes when the genre (locked tracks keep theirs) or the playability changes. Captured
    # before the updates below, from the stored values and the incoming ones the updates write.
    (
        "capture_track_change",
        f"""CREATE TEMP TABLE track_change AS
    SELECT * FROM (
        SELECT s.track_id, s.stored_genre_id AS old_genre_id,
            CASE WHEN s.is_locked THEN s.stored_genre_id ELSE s.genre_id END AS new_genre_id,
            s.stored_playable AS was_playable, {PLAYABLE.format("s")} AS is_playable
        FROM changed_song s
        WHERE NOT s.is_new AND s.is_stored
    ) c WHERE old_genre_id IS DISTINCT FROM new_genre_id OR was_playable IS DISTINCT FROM is_playable""",
    ),
    (
        "update_tracks",
        """UPDATE the_music_tree_genre_kit_track t SET
        title = s.title, genre_id = CASE WHEN s.is_locked THEN t.genre_id ELSE s.genre_id END, updated_on = now()
    FROM changed_song s WHERE t.uuid = s.track_id AND NOT s.is_new
        AND (t.title IS DISTINCT FROM s.title OR (NOT s.is_locked AND t.genre_id IS DISTINCT FROM s.genre_id))""",
    ),
    # The grow_song statement trigger is skipped for the whole merge (see `_merge`): its unindexed transition tables
    # made it cost minutes per 100k rows. The same per-playlist delta is taken here from the old values and applied
    # right after the update, before any rel changes, exactly when the trigger would have run.
    (
        "views_delta",
        """CREATE TEMP TABLE views_delta AS
    SELECT r.playlist_id, sum(coalesce(s.youtube_view_count, 0) - coalesce(s.stored_view_count, 0)) AS v
    FROM changed_song s
    JOIN the_music_tree_genre_kit_track_playlist_rel r ON r.track_id = s.track_id
    WHERE NOT s.is_new AND s.is_stored AND s.youtube_view_count IS DISTINCT FROM s.stored_view_count
    GROUP BY r.playlist_id""",
    ),
    (
        "update_songs",
        """UPDATE grow_song y SET
        youtube_video_id = s.youtube_video_id, youtube_unplayable_reason = s.youtube_unplayable_reason,
        youtube_view_count = s.youtube_view_count, first_release_year = s.first_release_year,
        recording_count = s.recording_count,
        youtube_region_restriction = s.youtube_region_restriction
    FROM changed_song s WHERE y.track_id = s.track_id AND NOT s.is_new
        AND (y.youtube_video_id IS DISTINCT FROM s.youtube_video_id
            OR y.youtube_unplayable_reason IS DISTINCT FROM s.youtube_unplayable_reason
            OR y.youtube_region_restriction IS DISTINCT FROM s.youtube_region_restriction
        OR y.youtube_view_count IS DISTINCT FROM s.youtube_view_count
            OR y.first_release_year IS DISTINCT FROM s.first_release_year
            OR y.recording_count IS DISTINCT FROM s.recording_count)""",
    ),
    (
        "apply_views_delta",
        """UPDATE grow_criteria_playlist cp SET views_count = cp.views_count + d.v
    FROM views_delta d WHERE cp.playlist_id = d.playlist_id AND d.v <> 0""",
    ),
    # Key order fills the pkey/track_id btrees sequentially instead of evicting a random index page per row.
    (
        "insert_tracks",
        """INSERT INTO the_music_tree_genre_kit_track (uuid, created_on, play_count, title, genre_id, user_id)
    SELECT track_id, now(), 0, title, genre_id, %(user)s FROM changed_song WHERE is_new
    ORDER BY track_id""",
    ),
    (
        "insert_songs",
        """INSERT INTO grow_song
        (track_id, youtube_video_id, is_manually_edited, youtube_unplayable_reason, youtube_view_count,
            musicbrainz_recording_id, first_release_year, recording_count, youtube_region_restriction, genre_id)
    SELECT track_id, youtube_video_id, false, youtube_unplayable_reason, youtube_view_count, mbid, first_release_year,
        recording_count, youtube_region_restriction, genre_id
    FROM changed_song WHERE is_new
    ORDER BY track_id""",
    ),
    # A legacy MBID-less artist with the song's artist name takes the MBID instead of a duplicate being created
    # (one legacy artist per name, one per MBID).
    (
        "adopt_legacy_artists",
        """UPDATE grow_artist a SET musicbrainz_artist_id = c.mbid FROM (
        SELECT DISTINCT ON (s.mbid) l.uuid, s.mbid
        FROM (
            SELECT DISTINCT ON (artist) artist, artist_mbid AS mbid FROM changed_song
            WHERE artist_mbid IS NOT NULL ORDER BY artist, artist_mbid
        ) s
        JOIN (
            SELECT DISTINCT ON (name) uuid, name FROM grow_artist
            WHERE musicbrainz_artist_id IS NULL AND user_id IS NOT DISTINCT FROM %(user)s ORDER BY name, created_on
        ) l ON l.name = s.artist
        WHERE NOT EXISTS (SELECT 1 FROM grow_artist x WHERE x.musicbrainz_artist_id = s.mbid)
        ORDER BY s.mbid, l.uuid
    ) c WHERE a.uuid = c.uuid""",
    ),
    # Details come with the artists import; a song only brings its artist's name and MBID.
    (
        "insert_mbid_artists",
        """INSERT INTO grow_artist (uuid, created_on, name, user_id, musicbrainz_artist_id, ended)
    SELECT gen_random_uuid(), now(), n.artist, %(user)s, n.mbid, false FROM (
        SELECT DISTINCT ON (artist_mbid) artist_mbid AS mbid, artist FROM changed_song
        WHERE artist_mbid IS NOT NULL ORDER BY artist_mbid, artist
    ) n
    ON CONFLICT (musicbrainz_artist_id) DO NOTHING""",
    ),
    (
        "insert_legacy_artists",
        """INSERT INTO grow_artist (uuid, created_on, name, user_id, ended)
    SELECT gen_random_uuid(), now(), n.artist, %(user)s, false
    FROM (SELECT DISTINCT artist FROM changed_song WHERE artist_mbid IS NULL) n
    WHERE NOT EXISTS (
        SELECT 1 FROM grow_artist a
        WHERE a.name = n.artist AND a.musicbrainz_artist_id IS NULL AND a.user_id IS NOT DISTINCT FROM %(user)s
    )""",
    ),
    # Upstream artist corrections reach existing tracks: every flagged song's track artists are re-synced.
    (
        "desired_artist",
        """CREATE TEMP TABLE desired_artist AS
    SELECT s.track_id, COALESCE(m.uuid, n.uuid) AS artist_id FROM changed_song s
    LEFT JOIN grow_artist m ON m.musicbrainz_artist_id = s.artist_mbid
    LEFT JOIN (
        -- An MBID-less song never borrows an MBID artist's name: a namesake would be credited.
        SELECT DISTINCT ON (name) uuid, name FROM grow_artist
        WHERE musicbrainz_artist_id IS NULL AND user_id IS NOT DISTINCT FROM %(user)s ORDER BY name, created_on
    ) n ON s.artist_mbid IS NULL AND n.name = s.artist
    WHERE s.artist_changed""",
    ),
    ("analyze_desired_artist", "ANALYZE desired_artist"),
    # One scan of the track artists; the delete and insert below then only diff the two temp tables.
    (
        "current_artist",
        """CREATE TEMP TABLE current_artist AS
    SELECT ta.id, ta.track_id, ta.artist_id FROM the_music_tree_genre_kit_track_artists ta
    JOIN changed_song s ON s.track_id = ta.track_id WHERE s.artist_changed""",
    ),
    ("analyze_current_artist", "ANALYZE current_artist"),
    (
        "delete_track_artists",
        """DELETE FROM the_music_tree_genre_kit_track_artists WHERE id IN (
        SELECT c.id FROM current_artist c
        WHERE NOT EXISTS (SELECT 1 FROM desired_artist d WHERE d.track_id = c.track_id AND d.artist_id = c.artist_id)
    )""",
    ),
    (
        "insert_track_artists",
        """INSERT INTO the_music_tree_genre_kit_track_artists (track_id, artist_id)
    SELECT d.track_id, d.artist_id FROM desired_artist d
    WHERE NOT EXISTS (SELECT 1 FROM current_artist c WHERE c.track_id = d.track_id AND c.artist_id = d.artist_id)
    ORDER BY d.track_id""",
    ),
    # Every new, changed or re-credited song, once its track, song and artist rows hold their final values.
    ("upsert_song_search", projection.upsert("SELECT track_id FROM changed_song")),
    # The artist song list: credits the artist steps removed, then the new or changed songs' rows.
    (
        "delete_artist_song_links",
        artist_song_projection.delete_removed_links("SELECT track_id FROM changed_song WHERE artist_changed"),
    ),
    ("upsert_artist_song", artist_song_projection.upsert("SELECT track_id FROM changed_song")),
]

# A reviewed run leaves the legacy genre column alone: its attributions are the only genre authority.
SEMANTIC_STEPS = {
    "update_tracks": """UPDATE the_music_tree_genre_kit_track t SET title = s.title, updated_on = now()
    FROM changed_song s WHERE t.uuid = s.track_id AND NOT s.is_new AND t.title IS DISTINCT FROM s.title""",
    "insert_tracks": """INSERT INTO the_music_tree_genre_kit_track (uuid, created_on, play_count, title, genre_id, user_id)
    SELECT track_id, now(), 0, title, NULL, %(user)s FROM changed_song WHERE is_new
    ORDER BY track_id""",
}
MATERIALIZE_SONG_GENRES = f"""UPDATE grow_song y SET genre_id = sg.uuid
    FROM changed_song s
    LEFT JOIN (the_music_tree_genre_kit_genregraphattribution ga
        JOIN the_music_tree_genre_kit_genregraphnode gn ON gn.id = ga.node_id AND gn.is_active
        JOIN grow_criteria sg ON sg.graph_node_id = gn.id)
        ON ga.track_id = s.track_id AND ga.dataset_id = '{DATASET_KEY}'
    WHERE y.track_id = s.track_id AND y.genre_id IS DISTINCT FROM sg.uuid"""
# Every track exists from here, and the playlist steps after it read the published genres.
PUBLISH_AFTER = "insert_songs"

AFTER_STALE_STEPS = [
    # Taken before the stale tracks' artist links are deleted: those artists lose a song too.
    (
        "count_artist",
        """CREATE TEMP TABLE count_artist AS
    SELECT artist_id FROM desired_artist WHERE artist_id IS NOT NULL
    UNION SELECT artist_id FROM current_artist
    UNION SELECT ta.artist_id FROM the_music_tree_genre_kit_track_artists ta JOIN stale s ON s.track_id = ta.track_id""",
    ),
    ("analyze_count_artist", "ANALYZE count_artist"),
    (
        "touched_playlist",
        """CREATE TEMP TABLE touched_playlist AS SELECT DISTINCT playlist_id FROM the_music_tree_genre_kit_track_playlist_rel
    WHERE track_id IN (SELECT track_id FROM stale)""",
    ),
    (
        "delete_stale_playlist_rels",
        "DELETE FROM the_music_tree_genre_kit_track_playlist_rel WHERE track_id IN (SELECT track_id FROM stale)",
    ),
    (
        "delete_stale_essential_songs",
        "DELETE FROM grow_genre_essential_songs WHERE song_id IN (SELECT track_id FROM stale)",
    ),
    (
        "delete_stale_track_artists",
        "DELETE FROM the_music_tree_genre_kit_track_artists WHERE track_id IN (SELECT track_id FROM stale)",
    ),
    ("delete_song_search", projection.delete("SELECT track_id FROM stale")),
    ("delete_artist_song", artist_song_projection.delete_songs("SELECT track_id FROM stale")),
    (
        "delete_stale_attribution_evidence",
        """DELETE FROM the_music_tree_genre_kit_genregraphattributionevidence
    WHERE attribution_id IN (SELECT id FROM the_music_tree_genre_kit_genregraphattribution
                             WHERE track_id IN (SELECT track_id FROM stale))""",
    ),
    (
        "delete_stale_attributions",
        "DELETE FROM the_music_tree_genre_kit_genregraphattribution WHERE track_id IN (SELECT track_id FROM stale)",
    ),
    (
        "delete_stale_assignment_states",
        "DELETE FROM the_music_tree_genre_kit_genregraphassignmentstate WHERE track_id IN (SELECT track_id FROM stale)",
    ),
    ("delete_stale_songs", "DELETE FROM grow_song WHERE track_id IN (SELECT track_id FROM stale)"),
    ("delete_stale_tracks", "DELETE FROM the_music_tree_genre_kit_track WHERE uuid IN (SELECT track_id FROM stale)"),
    # Each genre's playlists: its own and every graph ancestor's; genreless songs get the genreless playlist.
    (
        "genre_playlist",
        """CREATE TEMP TABLE genre_playlist AS
    WITH g AS (
        SELECT genre_id FROM (SELECT genre_id FROM changed_song UNION SELECT new_genre_id FROM track_change) x
        WHERE genre_id IS NOT NULL
    )
    SELECT g.genre_id, cp.playlist_id FROM g
    JOIN grow_criteria c ON c.uuid = g.genre_id
    JOIN the_music_tree_genre_kit_genregraphaccess a ON a.descendant_id = c.graph_node_id
        AND a.dataset_id = 'grow' AND a.scope = 'extended'
    JOIN grow_criteria anc ON anc.graph_node_id = a.ancestor_id
    JOIN grow_criteria_playlist cp ON cp.criteria_id = anc.uuid
    UNION SELECT g.genre_id, cp.playlist_id FROM g JOIN grow_criteria_playlist cp ON cp.criteria_id = g.genre_id""",
    ),
    (
        "genreless_playlist",
        """CREATE TEMP TABLE genreless_playlist AS
    SELECT cp.playlist_id FROM grow_criteria_playlist cp JOIN the_music_tree_genre_kit_playlist p ON p.uuid = cp.playlist_id
    WHERE cp.criteria_id IS NULL AND cp.type_id = %(genre_type)s AND p.user_id IS NOT DISTINCT FROM %(user)s""",
    ),
    (
        "desired_rel",
        f"""CREATE TEMP TABLE desired_rel AS
    SELECT s.track_id, gp.playlist_id, s.genre_id FROM changed_song s JOIN genre_playlist gp USING (genre_id)
    WHERE s.is_new AND {PLAYABLE.format("s")}
    UNION ALL
    SELECT s.track_id, g.playlist_id, NULL::uuid FROM changed_song s CROSS JOIN genreless_playlist g
    WHERE s.is_new AND s.genre_id IS NULL AND {PLAYABLE.format("s")}
    UNION ALL
    SELECT c.track_id, gp.playlist_id, c.new_genre_id FROM track_change c
    JOIN genre_playlist gp ON gp.genre_id = c.new_genre_id
    WHERE c.is_playable
    UNION ALL
    SELECT c.track_id, g.playlist_id, NULL::uuid FROM track_change c CROSS JOIN genreless_playlist g
    WHERE c.is_playable AND c.new_genre_id IS NULL""",
    ),
    (
        "delete_playlist_rels",
        """WITH removed AS (
        DELETE FROM the_music_tree_genre_kit_track_playlist_rel r USING track_change c
        WHERE r.track_id = c.track_id
            AND r.playlist_id IN (SELECT playlist_id FROM grow_criteria_playlist WHERE type_id = %(genre_type)s)
            AND NOT EXISTS (SELECT 1 FROM desired_rel d WHERE d.track_id = r.track_id AND d.playlist_id = r.playlist_id)
        RETURNING r.playlist_id
    )
    INSERT INTO touched_playlist SELECT DISTINCT playlist_id FROM removed""",
    ),
    ("new_rel", """CREATE TEMP TABLE new_rel (id bigint, playlist_id uuid)"""),
    # LIFO like a single-row insert: new rels take positions 1..n (last inserted first), kept rels follow in order.
    # Positions are set at insert time: updating a row inserted in the same transaction re-runs its FK checks.
    (
        "insert_playlist_rels",
        """WITH inserted AS (
        INSERT INTO the_music_tree_genre_kit_track_playlist_rel
            (created_on, playlist_id, track_id, user_id, position, genre_id)
        SELECT now(), d.playlist_id, d.track_id, %(user)s,
            row_number() OVER (PARTITION BY d.playlist_id ORDER BY d.track_id DESC), d.genre_id
        FROM desired_rel d
        WHERE NOT EXISTS (
            SELECT 1 FROM the_music_tree_genre_kit_track_playlist_rel r
            WHERE r.track_id = d.track_id AND r.playlist_id = d.playlist_id
        )
        ORDER BY d.playlist_id, d.track_id
        RETURNING id, playlist_id
    )
    INSERT INTO new_rel SELECT id, playlist_id FROM inserted""",
    ),
    (
        "reposition_playlist_rels",
        """UPDATE the_music_tree_genre_kit_track_playlist_rel r SET position = o.position FROM (
        SELECT r.id, coalesce(n.added, 0) + row_number() OVER (PARTITION BY r.playlist_id ORDER BY r.position) AS position
        FROM the_music_tree_genre_kit_track_playlist_rel r
        LEFT JOIN (SELECT playlist_id, count(*) AS added FROM new_rel GROUP BY playlist_id) n USING (playlist_id)
        WHERE r.playlist_id IN (SELECT playlist_id FROM touched_playlist UNION SELECT playlist_id FROM new_rel)
            AND r.position IS NOT NULL AND NOT EXISTS (SELECT 1 FROM new_rel x WHERE x.id = r.id)
    ) o WHERE r.id = o.id AND r.position IS DISTINCT FROM o.position""",
    ),
    # Time-ordered ids append to the pkey btree instead of evicting a random index page per row, as uuid4 did.
    (
        "insert_history",
        f"""INSERT INTO grow_history_entry
        (uuid, created_on, object_pk, action, old_value, new_value, content_type_id, user_id, actor_id)
    SELECT {UUID7}, now(), c.track_id, %(genre_changed)s, o.name, n.name, %(content_type)s, %(user)s, NULL
    FROM track_change c
    LEFT JOIN grow_criteria o ON o.uuid = c.old_genre_id
    LEFT JOIN grow_criteria n ON n.uuid = c.new_genre_id
    WHERE c.old_genre_id IS DISTINCT FROM c.new_genre_id
    ORDER BY c.track_id""",
    ),
    # Ranks artist search results; only artists whose tracks this run touched are recounted.
    (
        "refresh_recording_count",
        """WITH counted AS (
        SELECT c.artist_id, count(ta.track_id) AS n FROM count_artist c
        LEFT JOIN the_music_tree_genre_kit_track_artists ta ON ta.artist_id = c.artist_id
        GROUP BY c.artist_id
    )
    UPDATE grow_artist a SET recording_count = counted.n FROM counted
    WHERE a.uuid = counted.artist_id AND a.recording_count <> counted.n""",
    ),
]

# Every table the steps write, directly or through triggers (membership counts), in the order they are analyzed.
WRITTEN_MODELS = (
    Track,
    CriteriaPlaylist,
    Song,
    Track.artists.through,
    TrackPlaylistRel,
    GenreMembershipCount,
    GenreCatalogueCount,
    Artist,
    Genre.essential_songs.through,
    HistoryEntry,
    SongSearch,
    ArtistSong,
    GenreGraphEvidence,
    GenreGraphAttributionEvidence,
    GenreGraphAttribution,
    GenreGraphAssignmentState,
    GenreGraphAttributionRevision,
)


def merge_song_import_run(
    run_id: int, user_id: int | None, record: bool, attempt_id: int | None = None
) -> dict[str, Any]:
    """
    Merges a committed run's staged songs into the owner's `Song`s in one transaction: upsert by MBID
    (legacy MBID-less tracks adopted by video id), only changed rows written, locked (`is_manually_edited`) tracks
    keep their genre and are never deleted, every other track missing from the run is deleted (a `delta` run instead deletes only the tracks it lists), and genre-playlist
    rels follow genre and playability changes, holding playable songs only. Track artists not exactly the song's one
    MBID artist are re-synced: matched on MBID (a legacy MBID-less artist of the same name adopted), else on name; orphaned artists are left to the
    artists import, which owns their lifecycle. The genre is the one the
    staged assignment's active reference node maps to the genre; an assigned song whose node has no genre is stored
    with no genre and counted as skipped. Reviewed assignments are published after the songs exist, in the same
    transaction. A run without review metadata is rejected.
    """
    params = {
        "run": run_id,
        "user": user_id,
        "genre_changed": HistoryAction.GENRE_CHANGED.value,
        "genre_type": CriteriaTypePks.GENRE.value,
        "content_type": ContentType.objects.get_for_model(Song).pk,
    }
    live = False

    def merge() -> dict[str, Any]:
        nonlocal live
        result, live = _merge(run_id, params, record)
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

    return execute_merge(
        run_id,
        attempt_id,
        SongImportStaging,
        merge,
        after_commit,
        extra_staging_models=(SongAssignmentStaging,),
        public_errors=(StagedPartsChanged,),
    )


def _merge(run_id: int, params: dict, record: bool) -> tuple[dict[str, Any], bool]:
    run = BulkImportRun.objects.get(pk=run_id)
    delta = run.mode == BulkImportRun.Mode.DELTA
    with transaction.atomic(), ExitStack() as stack:
        # Serialize graph activation with publication, including runs uploaded before activation.
        lock_catalogue_sources()
        with report_step("validate_parts"):
            require_complete_run(run)
        if not CriteriaPlaylist.objects.filter(
            user_id=params["user"], criteria__isnull=True, type_id=params["genre_type"]
        ).exists():
            # Without it the song import files no genreless song in any playlist, and says nothing.
            raise ValueError("genre tree not imported: genreless playlist missing")
        dataset = stack.enter_context(
            assignment_write_transaction(expected_graph=run.graph_revision, expected_membership=run.membership_revision)
        )
        genre, stored = SEMANTIC_GENRE, SEMANTIC_STORED_GENRE
        changed_song = CHANGED_SONG.format(run_tracks=DELTA_RUN_TRACKS if delta else "", **stored)
        song_import = SONG_IMPORT.format(**genre)
        stale_tracks = STALE_TRACKS.format(missing=LISTED_IN_DELTA_RUN if delta else MISSING_FROM_FULL_RUN)
        cursor = stack.enter_context(connection.cursor())
        with report_step("prepare_tables"):
            cursor.execute(f"DROP TABLE IF EXISTS {TEMP_TABLES}")
        cursor.execute("SELECT set_config(%s, 'on', true)", [SKIP_VIEWS_COUNT_SONG_UPDATE])
        with report_step("lock_search_projection"):
            live = projection.lock_if_live(cursor)
            artist_song_live = artist_song_projection.lock_if_live(cursor)
        timings = run_steps(cursor, [("song_import", song_import)], params)
        with report_step("validate_staging"):
            cursor.execute("SELECT EXISTS (SELECT 1 FROM song_import)")
            if not delta and not cursor.fetchone()[0]:
                # Every unlocked track missing from the run is deleted, so an empty run would wipe the library.
                raise ValueError(f"import run {run_id} has no staged songs")
        body = [(label, SEMANTIC_STEPS.get(label, sql)) for label, sql in STEPS]
        steps = [("analyze_song_import", "ANALYZE song_import"), ("changed_song", changed_song), *body]
        steps = [*steps, ("stale_tracks", stale_tracks), *AFTER_STALE_STEPS, *analyze_steps(WRITTEN_MODELS)]
        if not live:
            steps = [step for step in steps if step[0] not in {"upsert_song_search", "delete_song_search"}]
        if not artist_song_live:
            steps = [
                step
                for step in steps
                if step[0] not in {"delete_artist_song_links", "upsert_artist_song", "delete_artist_song"}
            ]
        cut = [label for label, _ in steps].index(PUBLISH_AFTER) + 1
        # No step before the publication writes grow_song.genre_id. Under this flag the genre statement triggers, which
        # Postgres cannot scope to the genre_id column, skip those updates instead of joining their transition tables
        # against every playlist rel (#709); the grow_song guard rejects a genre change while it is on.
        cursor.execute("SELECT set_config(%s, 'on', true)", [SONG_GENRE_UNCHANGED])
        timings += run_steps(cursor, steps[: cut - 1], params)
        cursor.execute("SELECT set_config(%s, 'off', true)", [SONG_GENRE_UNCHANGED])
        # The song triggers stand down from the song inserts to the materialisation, which recomputes every genre this
        # run touched (new songs included) in one set-based step: per-row, the fill trigger derived each new song's
        # genre before its attribution existed, a lookup per row on a first load of 31M songs.
        cursor.execute("SELECT set_config('grow.membership_maintenance', 'on', true)")
        timings += run_steps(cursor, steps[cut - 1 : cut], params)
        started = perf_counter()
        with report_step("publish_assignments"):
            publish_assignments(run_id=run_id, dataset=dataset)
        with report_step("materialize_song_genres"):
            cursor.execute(MATERIALIZE_SONG_GENRES)
        cursor.execute("SELECT set_config('grow.membership_maintenance', 'off', true)")
        timings.append({"label": "publish_assignments", "rowcount": -1, "ms": int((perf_counter() - started) * 1000)})
        timings += run_steps(cursor, steps[cut:], params)
        with report_step("final_count_and_tables"):
            cursor.execute("SELECT count(*), count(*) FILTER (WHERE assigned AND genre_id IS NULL) FROM song_import")
            imported, skipped = cursor.fetchone()
            # Transaction-local, but a caller's outer transaction (tests) would otherwise keep it set past the merge.
            cursor.execute("SELECT set_config(%s, 'off', true)", [SKIP_VIEWS_COUNT_SONG_UPDATE])
            cursor.execute(f"DROP TABLE {TEMP_TABLES}")
        if record:
            ImportRun.objects.create(
                kind=ImportRun.Kind.SONGS, count=imported, skipped_count=skipped, step_timings=timings
            )
    return {"imported": imported, "skipped": skipped, "stepTimings": timings}, live
