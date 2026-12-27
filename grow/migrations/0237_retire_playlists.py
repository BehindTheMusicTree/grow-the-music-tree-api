"""Retire the Grow playlist tables (#805). Irreversible: restore schema and data from a backup to roll back.

The first operation only reads and aborts the whole migration, before any destructive statement, unless the view
weights that replace the genre playlist counters (migration 0236) are equal, genre by genre, to an oracle built from
the graph access rows and the songs alone. Historical counters may differ from that oracle only through stale or
missing links, which are reported.
"""

import logging

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

logger = logging.getLogger(__name__)

DATASET_KEY = "grow"
EXAMPLES = 5
PLAYABLE = "genre_id IS NOT NULL AND youtube_video_id IS NOT NULL AND youtube_unplayable_reason IS NULL"
REL = "the_music_tree_genre_kit_track_playlist_rel"
PLAYLIST = "the_music_tree_genre_kit_playlist"
TRACK = "the_music_tree_genre_kit_track"

# Genre pairs (itself and its graph-access descendants) that the retired genre playlists were filled from.
PAIRS = f"""CREATE TEMP TABLE retire_pair ON COMMIT DROP AS
    WITH genre AS (
        SELECT g.criteria_ptr_id AS id, c.graph_node_id AS node
        FROM grow_genre g JOIN grow_criteria c ON c.uuid = g.criteria_ptr_id
    )
    SELECT id AS ancestor, id AS descendant FROM genre
    UNION
    SELECT a.id, d.id FROM genre a
    JOIN the_music_tree_genre_kit_genregraphaccess x
        ON x.ancestor_id = a.node AND x.dataset_id = '{DATASET_KEY}' AND x.scope = 'extended'
    JOIN genre d ON d.node = x.descendant_id"""

# `weighted` reproduces `grow.genre_music.views.genre_views_count`; `linked` is the sum the counter triggers maintain.
COMPARISON = f"""CREATE TEMP TABLE retire_comparison ON COMMIT DROP AS
    WITH direct AS (
        SELECT genre_id, sum(coalesce(youtube_view_count, 0)) AS views FROM grow_song WHERE {PLAYABLE} GROUP BY 1
    ),
    oracle AS (
        SELECT p.ancestor AS id, coalesce(sum(direct.views), 0) AS views
        FROM retire_pair p LEFT JOIN direct ON direct.genre_id = p.descendant GROUP BY 1
    ),
    weighted AS (
        SELECT g.criteria_ptr_id AS id,
            coalesce((SELECT views_count FROM grow_genre_view_weight w WHERE w.genre_id = g.criteria_ptr_id), 0)
            + coalesce((
                SELECT sum(w.views_count) FROM grow_genre_view_weight w WHERE w.genre_id IN (
                    SELECT descendant_id FROM grow_genre_closure
                    WHERE ancestor_id = g.criteria_ptr_id AND scope = 'extended' AND descendant_id <> g.criteria_ptr_id
                )
            ), 0) AS views
        FROM grow_genre g
    ),
    linked AS (
        SELECT r.playlist_id, sum(coalesce(s.youtube_view_count, 0)) AS views,
            count(*) - count(DISTINCT r.track_id) AS duplicates
        FROM {REL} r JOIN grow_song s ON s.track_id = r.track_id
        WHERE r.playlist_id IN (SELECT playlist_id FROM grow_criteria_playlist)
        GROUP BY 1
    )
    SELECT g.criteria_ptr_id AS id, cp.playlist_id, cp.views_count AS stored, coalesce(l.views, 0) AS linked,
        coalesce(l.duplicates, 0) AS duplicates, o.views AS oracle, w.views AS weighted
    FROM grow_genre g
    LEFT JOIN grow_criteria_playlist cp ON cp.criteria_id = g.criteria_ptr_id
    LEFT JOIN linked l ON l.playlist_id = cp.playlist_id
    LEFT JOIN oracle o ON o.id = g.criteria_ptr_id
    LEFT JOIN weighted w ON w.id = g.criteria_ptr_id"""

ANOMALIES = {
    "genre without a playlist": "playlist_id IS NULL",
    "genre with several playlists": (
        "id IN (SELECT id FROM retire_comparison GROUP BY id HAVING count(*) > 1)"
    ),
    "song linked twice": "duplicates <> 0",
    "stored counter differs from its links": "stored IS DISTINCT FROM linked",
    "new weight differs from the oracle": "weighted IS DISTINCT FROM oracle",
}

# Links of a diverging genre that the oracle lacks (stale), and oracle pairs that lack a link (missing).
DIVERGENCE = f"""WITH diverging AS (
        SELECT id, playlist_id, stored, oracle FROM retire_comparison WHERE stored IS DISTINCT FROM oracle
    ),
    expected AS (
        SELECT d.id, s.track_id, coalesce(s.youtube_view_count, 0) AS views
        FROM diverging d
        JOIN retire_pair p ON p.ancestor = d.id
        JOIN grow_song s ON s.genre_id = p.descendant AND {PLAYABLE}
    ),
    actual AS (
        SELECT d.id, s.track_id, coalesce(s.youtube_view_count, 0) AS views
        FROM diverging d
        JOIN {REL} r ON r.playlist_id = d.playlist_id
        JOIN grow_song s ON s.track_id = r.track_id
    ),
    stale AS (
        SELECT id, count(*) AS links, sum(views) AS views FROM (
            SELECT * FROM actual EXCEPT SELECT * FROM expected
        ) x GROUP BY 1
    ),
    missing AS (
        SELECT id, count(*) AS links, sum(views) AS views FROM (
            SELECT * FROM expected EXCEPT SELECT * FROM actual
        ) x GROUP BY 1
    )
    SELECT d.id, d.stored - d.oracle, coalesce(stale.links, 0), coalesce(stale.views, 0),
        coalesce(missing.links, 0), coalesce(missing.views, 0)
    FROM diverging d
    LEFT JOIN stale ON stale.id = d.id
    LEFT JOIN missing ON missing.id = d.id
    ORDER BY abs(d.stored - d.oracle) DESC, d.id"""


def check_view_parity(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        # Readers keep going; no write can slip between the comparison and the end of the migration.
        cursor.execute(
            f"LOCK TABLE grow_song, {REL}, grow_criteria_playlist, grow_genre_closure, grow_genre_view_weight "
            "IN EXCLUSIVE MODE"
        )
        cursor.execute(PAIRS)
        cursor.execute(COMPARISON)
        cursor.execute("SELECT count(DISTINCT id) FROM retire_comparison")
        compared = cursor.fetchone()[0]
        cursor.execute("SELECT count(*) FROM grow_genre")
        genres = cursor.fetchone()[0]
        failures = [] if compared == genres else [f"compared {compared} of {genres} genres"]
        for name, condition in ANOMALIES.items():
            cursor.execute(f"SELECT count(*) FROM retire_comparison WHERE {condition}")
            count = cursor.fetchone()[0]
            if count:
                cursor.execute(
                    f"SELECT id, stored, linked, oracle, weighted FROM retire_comparison WHERE {condition} "
                    f"ORDER BY id LIMIT {EXAMPLES}"
                )
                examples = [(str(row[0]), *row[1:]) for row in cursor.fetchall()]
                failures.append(f"{name}: {count}, e.g. (genre, stored, linked, oracle, weighted) {examples}")
        if failures:
            raise RuntimeError("Genre view parity failed, nothing was dropped. " + "; ".join(failures))

        cursor.execute(DIVERGENCE)
        divergences = cursor.fetchall()
        unexplained = [str(row[0]) for row in divergences if row[1] != row[3] - row[5]]
        if unexplained:
            raise RuntimeError(f"Unexplained genre view divergences, nothing was dropped: {unexplained[:EXAMPLES]}")
        logger.warning(
            "Genre view parity: %s genres compared, %s historical counters explained by stale or missing links; "
            "(genre, delta, stale links, stale views, missing links, missing views) e.g. %s",
            genres,
            len(divergences),
            [(str(row[0]), *row[1:]) for row in divergences[:EXAMPLES]],
        )


def delete_playlist_plays(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.app_label, c.model, count(*) FROM grow_play p "
            "JOIN django_content_type c ON c.id = p.content_type_id GROUP BY 1, 2 ORDER BY 1, 2"
        )
        inventory = cursor.fetchall()
        cursor.execute("SELECT count(*) FROM grow_manual_playlist")
        logger.warning("Retiring %s manual playlists; plays by content type: %s", cursor.fetchone()[0], inventory)
        cursor.execute(
            "DELETE FROM grow_play WHERE content_type_id IN (SELECT id FROM django_content_type WHERE "
            "(app_label = 'grow' AND model IN ('criteriaplaylist', 'genreplaylist', 'tagplaylist', 'manualplaylist')) "
            "OR (app_label = 'the_music_tree_genre_kit' AND model = 'playlist'))"
        )


def _drop_triggers(table: str, *names: str) -> list[str]:
    return [f"DROP TRIGGER {name} ON {table}" for name in names]


_EVENTS = ("delete", "insert", "update")

# Functions reading the retired tables, and every trigger calling them on tables that stay or go later.
DROP_TRIGGERS = [
    *_drop_triggers(
        "grow_song",
        *[f"genre_membership_s_{event}" for event in _EVENTS],
        "rebuild_genre_membership_counts",
        "sync_rel_genre_from_track",
        "views_count_song_update",
    ),
    *_drop_triggers(
        TRACK, *[f"genre_membership_t_{event}" for event in _EVENTS], "rebuild_genre_membership_counts"
    ),
    *_drop_triggers(
        REL,
        *[f"genre_membership_r_{event}" for event in _EVENTS],
        *[f"views_count_rel_{event}" for event in ("delete", "insert", "truncate")],
        "rebuild_genre_membership_counts",
        "fill_rel_genre_from_track",
        "lock_genre_membership_sources",
    ),
    *_drop_triggers(
        PLAYLIST,
        *[f"genre_membership_p_{event}" for event in _EVENTS],
        "rebuild_genre_membership_counts",
        "lock_genre_membership_sources",
    ),
    *_drop_triggers(
        "grow_criteria_playlist",
        *[f"genre_membership_c_{event}" for event in _EVENTS],
        "rebuild_genre_membership_counts",
        "lock_genre_membership_sources",
    ),
    *[f"DROP FUNCTION genre_membership_{alias}_{event}()" for alias in "cprst" for event in _EVENTS],
    "DROP FUNCTION rebuild_genre_membership_counts()",
    "DROP FUNCTION apply_genre_membership_deltas(jsonb)",
    "DROP FUNCTION sync_rel_genre_from_track()",
    "DROP FUNCTION fill_rel_genre_from_track()",
    *[f"DROP FUNCTION views_count_rel_{event}()" for event in ("delete", "insert", "truncate")],
    "DROP FUNCTION views_count_song_update()",
]

# Frozen copies of `grow.genre_graph.closure_projection`, keyed without the ancestor's playlist.
PROJECT_SQL = """
    INSERT INTO grow_genre_closure (ancestor_id, scope, descendant_id)
    SELECT ac.uuid, a.scope, dc.uuid
    FROM the_music_tree_genre_kit_genregraphaccess a
    JOIN the_music_tree_genre_kit_genregraphnode an ON an.id = a.ancestor_id AND an.is_active
    JOIN the_music_tree_genre_kit_genregraphnode dn ON dn.id = a.descendant_id AND dn.is_active
    JOIN grow_criteria ac ON ac.graph_node_id = a.ancestor_id
    JOIN grow_criteria dc ON dc.graph_node_id = a.descendant_id
    WHERE a.dataset_id = %s AND (ac.tree_name = 'global' OR a.scope = 'extended')
"""
CLASSIFICATION_SQL = """
    WITH RECURSIVE reach (descendant, ancestor) AS (
        SELECT c.uuid, c.uuid FROM grow_criteria c
        JOIN the_music_tree_genre_kit_genregraphnode n ON n.id = c.graph_node_id AND n.is_active
        WHERE n.dataset_id = %s
        UNION
        SELECT r.descendant, p.parent_id FROM reach r
        JOIN grow_genre_classification_parent p ON p.child_id = r.ancestor
    )
    INSERT INTO grow_genre_closure (ancestor_id, scope, descendant_id)
    SELECT r.ancestor, 'classification', r.descendant FROM reach r
"""
CLOSURE = "SELECT ancestor_id, scope, descendant_id FROM grow_genre_closure"


def snapshot_closure(apps, schema_editor):
    schema_editor.execute(f"CREATE TEMP TABLE retire_closure ON COMMIT DROP AS {CLOSURE}")


def reproject_closure(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("DELETE FROM grow_genre_closure")
        cursor.execute(PROJECT_SQL, [DATASET_KEY])
        cursor.execute(CLASSIFICATION_SQL, [DATASET_KEY])
        cursor.execute(
            f"SELECT count(*) FROM ((SELECT * FROM retire_closure EXCEPT {CLOSURE}) UNION ALL "
            f"({CLOSURE} EXCEPT SELECT * FROM retire_closure)) x"
        )
        changed = cursor.fetchone()[0]
    if changed:
        raise RuntimeError(f"Closure reprojection changed {changed} rows: publish the graph first")


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0236_genre_view_weights"),
        ("the_music_tree_genre_kit", "0034_remove_track_genre"),
        migrations.swappable_dependency(settings.CRITERIA_MODEL),
    ]
    run_before = [("the_music_tree_genre_kit", "0035_remove_track_playlists_and_more")]

    operations = [
        migrations.RunPython(check_view_parity),
        migrations.RunPython(snapshot_closure),
        migrations.RunPython(delete_playlist_plays),
        migrations.RunSQL(DROP_TRIGGERS),
        migrations.RemoveConstraint(model_name="genreclosure", name="genre_closure_unique"),
        migrations.RemoveField(model_name="genreclosure", name="playlist"),
        migrations.AlterField(
            model_name="genreclosure",
            name="ancestor",
            field=models.ForeignKey(
                db_index=False,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="+",
                to=settings.CRITERIA_MODEL,
            ),
        ),
        migrations.DeleteModel(name="GenrePlaylist"),
        migrations.DeleteModel(name="TagPlaylist"),
        migrations.DeleteModel(name="GenreMembershipCount"),
        migrations.DeleteModel(name="ManualPlaylist"),
        migrations.DeleteModel(name="CriteriaPlaylist"),
        migrations.AddConstraint(
            model_name="genreclosure",
            constraint=models.UniqueConstraint(
                fields=("ancestor", "scope", "descendant"), name="genre_closure_unique"
            ),
        ),
        migrations.RunPython(reproject_closure),
    ]
