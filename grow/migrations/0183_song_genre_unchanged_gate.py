"""Let the song merge skip the genre statement triggers on grow_song updates that never write genre_id.

Postgres forbids a column list (`UPDATE OF genre_id`) on triggers with transition tables, so the three genre triggers
fired on every grow_song UPDATE. On staging (31M songs, 2.7M playlist rels), `sync_rel_genre_from_track` joined a
~370k-row delta update against every rel before filtering out the unchanged genres, and the merge's `update_songs`
step ran into the 8 h worker timeout (#709).

The merge sets `grow.song_genre_unchanged` around the steps that never write genre_id; a statement `WHEN` then keeps
the trigger functions from running at all. The guard turns a genre change under the flag into an error, so the flag
cannot hide a write the triggers should have seen. SQLite keeps its row triggers, which already compare the genre.
"""

from importlib import import_module

from django.db import migrations

BOUNDARY = import_module("grow.migrations.0140_song_membership_boundary")
SONG = BOUNDARY.SONG
OFF = import_module("grow.migrations.0143_song_genre_triggers_null_flag").OFF
GENRE_CHANGES = "COALESCE(current_setting('grow.song_genre_unchanged', true), '') <> 'on'"
TRIGGERS = ("genre_catalogue_s_update", "genre_membership_s_update", "sync_rel_genre_from_track")


def create_triggers(schema_editor, when: str) -> None:
    for name in TRIGGERS:
        schema_editor.execute(f"DROP TRIGGER {name} ON {SONG}")
        schema_editor.execute(f"""CREATE TRIGGER {name} AFTER UPDATE ON {SONG}
            REFERENCING NEW TABLE AS new_rows OLD TABLE AS old_rows
            FOR EACH STATEMENT {when} EXECUTE FUNCTION {name}()""")


def create_guard(schema_editor, unchanged_check: str) -> None:
    schema_editor.execute(f"""CREATE OR REPLACE FUNCTION grow_song_genre_guard() RETURNS trigger AS $$
        BEGIN
            {unchanged_check}
            IF pg_trigger_depth() <= 1 AND {OFF} AND NEW.genre_id IS NOT NULL
               AND NEW.genre_id IS DISTINCT FROM grow_effective_genre(NEW.track_id) THEN
                RAISE EXCEPTION 'grow_song.genre_id is derived from the grow dataset and cannot be written directly'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END; $$ LANGUAGE plpgsql""")


def forward(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    create_triggers(schema_editor, f"WHEN ({GENRE_CHANGES})")
    create_guard(
        schema_editor,
        f"""IF NOT ({GENRE_CHANGES}) THEN
                RAISE EXCEPTION 'grow_song.genre_id cannot change while grow.song_genre_unchanged is on'
                    USING ERRCODE = '23514';
            END IF;""",
    )


def backward(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    create_triggers(schema_editor, "")
    create_guard(schema_editor, "")


class Migration(migrations.Migration):
    dependencies = [("grow", "0182_entity_additions_country_kind")]
    operations = [migrations.RunPython(forward, backward)]
