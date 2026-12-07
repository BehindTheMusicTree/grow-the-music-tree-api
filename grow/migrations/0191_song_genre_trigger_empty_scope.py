"""Drive the song genre refresh from the trigger's scope instead of from grow_song.

The eight statement triggers of 0140 ran `UPDATE grow_song ... WHERE track_id IN (<scope>) AND genre_id IS DISTINCT
FROM grow_effective_genre(track_id)`. The planner pushes the second condition down as a filter on the grow_song scan,
and transition tables carry no column statistics, so a large estimated scope picked a Seq Scan over 31M songs that
evaluated the function on each of them, even when the scope was empty (#755). A kit backfill that only sets
`is_overview` on the nodes spent hours there.

The functions now return when the scope is empty and otherwise evaluate the function once per scoped track.
"""

from importlib import import_module

from django.db import migrations

BOUNDARY = import_module("grow.migrations.0140_song_membership_boundary")
TRACK, ATTRIBUTION, NODE, CRITERIA = BOUNDARY.TRACK, BOUNDARY.ATTRIBUTION, BOUNDARY.NODE, BOUNDARY.CRITERIA
SONG, SKIP = BOUNDARY.SONG, BOUNDARY.SKIP


def node_tracks(node_ids):
    return f"SELECT track_id FROM {ATTRIBUTION} WHERE node_id IN ({node_ids})"


def changed(changed_columns, key):
    return f"""SELECT n.{key} FROM new_rows n JOIN old_rows o ON o.{key} = n.{key}
            WHERE {" OR ".join(f"o.{c} IS DISTINCT FROM n.{c}" for c in changed_columns)}"""


NEW_IDS, OLD_IDS = "SELECT track_id FROM new_rows", "SELECT track_id FROM old_rows"
SCOPES = {
    (TRACK, "UPDATE"): changed(("genre_id",), "uuid"),
    (ATTRIBUTION, "INSERT"): NEW_IDS,
    (ATTRIBUTION, "UPDATE"): f"{NEW_IDS} UNION {OLD_IDS}",
    (ATTRIBUTION, "DELETE"): OLD_IDS,
    (NODE, "UPDATE"): node_tracks(changed(("is_active", "dataset_id"), "id")),
    (CRITERIA, "INSERT"): node_tracks("SELECT graph_node_id FROM new_rows WHERE graph_node_id IS NOT NULL"),
    (CRITERIA, "UPDATE"): node_tracks(
        """SELECT n.graph_node_id FROM new_rows n JOIN old_rows o ON o.uuid = n.uuid
            WHERE o.graph_node_id IS DISTINCT FROM n.graph_node_id AND n.graph_node_id IS NOT NULL
            UNION SELECT o.graph_node_id FROM new_rows n JOIN old_rows o ON o.uuid = n.uuid
            WHERE o.graph_node_id IS DISTINCT FROM n.graph_node_id AND o.graph_node_id IS NOT NULL"""
    ),
    (CRITERIA, "DELETE"): node_tracks("SELECT graph_node_id FROM old_rows WHERE graph_node_id IS NOT NULL"),
}


def function_name(table, event):
    return f"grow_song_genre_{table.removeprefix('the_music_tree_genre_kit_')}_{event.lower()}"


def legacy_body(scope):
    return f"""
            BEGIN
                IF {SKIP} THEN RETURN NULL; END IF;
                UPDATE {SONG} s SET genre_id = grow_effective_genre(s.track_id)
            WHERE s.track_id IN ({scope}) AND s.genre_id IS DISTINCT FROM grow_effective_genre(s.track_id);
                RETURN NULL;
            END; """


def fixed_body(scope):
    return f"""
            BEGIN
                IF {SKIP} THEN RETURN NULL; END IF;
                IF NOT EXISTS ({scope}) THEN RETURN NULL; END IF;
                WITH scoped AS MATERIALIZED (
                    SELECT DISTINCT track_id FROM ({scope}) AS scope(track_id) WHERE track_id IS NOT NULL
                ), target AS MATERIALIZED (
                    SELECT track_id, grow_effective_genre(track_id) AS genre_id FROM scoped
                )
                UPDATE {SONG} s SET genre_id = t.genre_id FROM target t
                WHERE s.track_id = t.track_id AND s.genre_id IS DISTINCT FROM t.genre_id;
                RETURN NULL;
            END; """


def replace_functions(schema_editor, body):
    if schema_editor.connection.vendor != "postgresql":
        return
    for (table, event), scope in SCOPES.items():
        schema_editor.execute(
            f"CREATE OR REPLACE FUNCTION {function_name(table, event)}() RETURNS trigger AS $$"
            f"{body(scope)}$$ LANGUAGE plpgsql"
        )


def forward(apps, schema_editor):
    replace_functions(schema_editor, fixed_body)


def backward(apps, schema_editor):
    replace_functions(schema_editor, legacy_body)


class Migration(migrations.Migration):
    dependencies = [("grow", "0190_drop_genre_trees_import")]
    operations = [migrations.RunPython(forward, backward)]
