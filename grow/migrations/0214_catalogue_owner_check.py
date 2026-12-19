"""Forbid a catalogue owner on the ten tables that held one (#898), without scanning them.

Each `CHECK (user_id IS NULL) NOT VALID` constraint takes its lock briefly and validates new writes at once; existing
rows are checked by the following migration, which runs in its own transaction so the scan does not hold the lock
taken here. The constraints are named per table so a validation failure names the offending table.
"""

from django.db import migrations

TABLES = (
    "grow_album",
    "grow_artist",
    "grow_criteria",
    "grow_curation_entry",
    "grow_genre_edge_rule",
    "grow_history_entry",
    "grow_play",
    "the_music_tree_genre_kit_track",
    "the_music_tree_genre_kit_playlist",
    "the_music_tree_genre_kit_track_playlist_rel",
)


def constraint_name(table: str) -> str:
    return f"{table}_no_catalogue_owner"


def add_sql(table: str) -> str:
    name = constraint_name(table)
    return f"""
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = '{name}') THEN
        ALTER TABLE {table} ADD CONSTRAINT {name} CHECK (user_id IS NULL) NOT VALID;
    END IF;
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0213_import_actor_expand"),
    ]

    operations = [
        migrations.RunSQL(
            sql=["SET LOCAL lock_timeout = '5s'", *(add_sql(table) for table in TABLES)],
            reverse_sql=[f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {constraint_name(table)}" for table in TABLES],
        ),
    ]
