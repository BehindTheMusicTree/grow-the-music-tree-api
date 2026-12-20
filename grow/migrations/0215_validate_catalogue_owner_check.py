"""Validate the catalogue-owner constraints of 0214 against the existing rows (#898).

Validation holds only SHARE UPDATE EXCLUSIVE, so writes continue while it scans. A table that still holds an owner
makes this migration fail and names it: stop and investigate, do not update or reassign those rows.
"""

from django.db import migrations

# Duplicated from 0214 on purpose: migrations do not import each other.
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


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0214_catalogue_owner_check"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[f"ALTER TABLE {table} VALIDATE CONSTRAINT {table}_no_catalogue_owner" for table in TABLES],
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
