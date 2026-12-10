"""Retire the legacy `Track.genre_id` authority: a song's effective genre comes only from the `grow` dataset.

Until now `grow_effective_genre` fell back to `Track.genre_id` while no `grow` dataset existed (0140), and a track
update trigger (0191) refreshed `grow_song.genre_id` when that kit column changed. Neither is read any more. The kit
column stays in the database, which the kit and `hear` still own; its stale values are left in place rather than
cleared by a table-wide UPDATE.

Refuses to run while a canonical song still has a genre and no `grow` dataset exists to replace it: that genre would
otherwise be dropped silently. An empty database, or one whose reference graph is imported, passes.
"""

from importlib import import_module

from django.db import migrations

BOUNDARY = import_module("grow.migrations.0140_song_membership_boundary")
REFRESH = import_module("grow.migrations.0191_song_genre_trigger_empty_scope")
TRACK, ATTRIBUTION, NODE, CRITERIA = BOUNDARY.TRACK, BOUNDARY.ATTRIBUTION, BOUNDARY.NODE, BOUNDARY.CRITERIA
DATASET, SONG = BOUNDARY.DATASET, BOUNDARY.SONG


def forward(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            f"""SELECT NOT EXISTS (SELECT 1 FROM {DATASET} WHERE key = 'grow') AND EXISTS (
            SELECT 1 FROM {SONG} s JOIN {TRACK} t ON t.uuid = s.track_id
            WHERE t.user_id IS NULL AND s.genre_id IS NOT NULL)"""
        )
        if cursor.fetchone()[0]:
            raise RuntimeError("Import the reference graph before migrating: songs still carry legacy genres")
    schema_editor.execute(
        f"""CREATE OR REPLACE FUNCTION grow_effective_genre(p_track uuid) RETURNS uuid AS $$
        SELECT c.uuid FROM {ATTRIBUTION} a
        JOIN {NODE} n ON n.id = a.node_id AND n.dataset_id = 'grow' AND n.is_active
        JOIN {CRITERIA} c ON c.graph_node_id = a.node_id
        WHERE a.track_id = p_track LIMIT 1 $$ LANGUAGE sql STABLE"""
    )
    schema_editor.execute(f"DROP TRIGGER {REFRESH.function_name(TRACK, 'UPDATE')} ON {TRACK}")
    schema_editor.execute(f"DROP FUNCTION {REFRESH.function_name(TRACK, 'UPDATE')}()")
    # The first import materialises every song itself (SongMaterialization). Left in place, this trigger would clear
    # them all earlier, before any attribution exists; the delete trigger stays as the removal safety net.
    schema_editor.execute(f"DROP TRIGGER grow_song_genre_dataset_insert ON {DATASET}")


def backward(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(
        f"""CREATE OR REPLACE FUNCTION grow_effective_genre(p_track uuid) RETURNS uuid AS $$
        SELECT {BOUNDARY.effective("p_track")} $$ LANGUAGE sql STABLE"""
    )
    name = REFRESH.function_name(TRACK, "UPDATE")
    schema_editor.execute(
        f"CREATE FUNCTION {name}() RETURNS trigger AS $$"
        f"{REFRESH.fixed_body(REFRESH.SCOPES[(TRACK, 'UPDATE')])}$$ LANGUAGE plpgsql"
    )
    schema_editor.execute(
        f"""CREATE TRIGGER {name} AFTER UPDATE ON {TRACK}
        REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION {name}()"""
    )
    schema_editor.execute(
        f"""CREATE TRIGGER grow_song_genre_dataset_insert AFTER INSERT ON {DATASET}
        REFERENCING NEW TABLE AS changes FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_dataset()"""
    )


class Migration(migrations.Migration):
    dependencies = [("grow", "0198_null_genre_playlist_positions")]

    operations = [
        migrations.RunPython(forward, backward),
        migrations.RemoveField(model_name="genregraphimport", name="has_initial_assignment_backup"),
        migrations.DeleteModel(name="GenreGraphAssignmentBackup"),
    ]
