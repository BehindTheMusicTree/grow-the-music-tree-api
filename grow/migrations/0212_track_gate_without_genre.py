"""Rebuild the genre membership gate on the kit track table without its `genre_id` column.

Migration 0108 installed `lock_genre_membership_sources` on the track table with `UPDATE OF uuid, genre_id, user_id`.
`DROP COLUMN ... CASCADE` (kit 0034) removes every trigger that names the column, so the gate would be lost with it,
and its INSERT, DELETE and TRUNCATE coverage with it. This runs before kit 0034 and recreates the trigger on the
columns that remain. Reversed after kit 0034 is reversed, the column is back and the 0108 definition is restored.

`user_id` stays in the list as kit-only private scoping: Grow's CHECK keeps it NULL (#907).
"""

from django.db import migrations

TRACK = "the_music_tree_genre_kit_track"
GATE = "lock_genre_membership_sources"


def install(columns):
    def run(apps, schema_editor):
        if schema_editor.connection.vendor != "postgresql":
            return
        schema_editor.execute(f"DROP TRIGGER IF EXISTS {GATE} ON {TRACK}")
        schema_editor.execute(
            f"CREATE TRIGGER {GATE} BEFORE INSERT OR UPDATE OF {columns} OR DELETE OR TRUNCATE "
            f"ON {TRACK} FOR EACH STATEMENT EXECUTE FUNCTION {GATE}()"
        )

    return run


class Migration(migrations.Migration):
    dependencies = [("grow", "0211_remove_genre_last_seen_run")]
    run_before = [("the_music_tree_genre_kit", "0034_remove_track_genre")]

    operations = [
        migrations.RunPython(install("uuid, user_id"), install("uuid, genre_id, user_id")),
    ]
