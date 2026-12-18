from django.db import migrations, models

OLD_INDEX = models.Index(fields=["playlist", "genre", "position", "id"], name="tpr_playlist_genre_pos_idx")
OLD_COLUMNS = "playlist_id, genre_id, position, id"
NEW_INDEX = models.Index(fields=["playlist", "genre", "track"], name="tpr_playlist_genre_track_idx")
NEW_COLUMNS = "playlist_id, genre_id, track_id"


# CONCURRENTLY: a plain CREATE INDEX blocks writes on the ~440k-row rel table. SQLite (tests) has no concurrent
# variant. IF EXISTS first: a build killed mid-way leaves an INVALID index, which is dropped and rebuilt on retry.
def _swap_indexes(apps, schema_editor, *, create, create_columns, drop) -> None:
    rel = apps.get_model("the_music_tree_genre_kit", "TrackPlaylistRel")
    if schema_editor.connection.vendor != "postgresql":
        schema_editor.add_index(rel, create)
        schema_editor.remove_index(rel, drop)
        return
    quote = schema_editor.quote_name
    schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {quote(create.name)}")
    schema_editor.execute(
        f"CREATE INDEX CONCURRENTLY {quote(create.name)} ON {quote(rel._meta.db_table)} ({create_columns})"
    )
    schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {quote(drop.name)}")


def add_track_index(apps, schema_editor):
    _swap_indexes(apps, schema_editor, create=NEW_INDEX, create_columns=NEW_COLUMNS, drop=OLD_INDEX)


def restore_position_index(apps, schema_editor):
    _swap_indexes(apps, schema_editor, create=OLD_INDEX, create_columns=OLD_COLUMNS, drop=NEW_INDEX)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("the_music_tree_genre_kit", "0030_graph_dataset_metadata"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveIndex(model_name="trackplaylistrel", name=OLD_INDEX.name),
                migrations.AddIndex(model_name="trackplaylistrel", index=NEW_INDEX),
            ],
            database_operations=[migrations.RunPython(add_track_index, restore_position_index)],
        ),
    ]
