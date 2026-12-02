"""Version the genre closures apart from the genre tree token.

The tree token changes on every song or membership write, while the closures only read the published graph
and the canonical genre rows mapped onto it. ``closure_token`` changes on those writes only, so the closure
caches survive song writes.
"""

import uuid

from django.db import migrations, models

# Table -> UPDATE columns the closures read (None: any update).
TRACKED = {
    "grow_criteria": ["uuid", "name", "tree_name", "graph_node_id", "user_id"],
    "grow_criteria_playlist": ["criteria_id", "playlist_id"],
    "the_music_tree_genre_kit_genregraphdataset": ["revision"],
    "the_music_tree_genre_kit_genregraphnode": ["is_active", "dataset_id"],
    "the_music_tree_genre_kit_genregraphaccess": None,
}
TRIGGER = "bump_genre_closure_version"
VERSION_TABLE = "grow_genre_tree_version"

POSTGRES_FUNCTION = f"""
CREATE OR REPLACE FUNCTION {TRIGGER}() RETURNS trigger AS $$
BEGIN
    UPDATE grow_genre_tree_version SET closure_token = gen_random_uuid() WHERE id = 1;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
"""


def _update_event(table: str) -> str:
    columns = TRACKED[table]
    return f"UPDATE OF {', '.join(columns)}" if columns else "UPDATE"


def add_column(apps, schema_editor):
    # Raw ALTER: Django's AddField remakes the table on SQLite, which breaks the triggers that update it.
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        schema_editor.execute(
            f"ALTER TABLE {VERSION_TABLE} ADD COLUMN closure_token uuid NOT NULL DEFAULT gen_random_uuid()"
        )
        schema_editor.execute(f"ALTER TABLE {VERSION_TABLE} ALTER COLUMN closure_token DROP DEFAULT")
    elif vendor == "sqlite":
        schema_editor.execute(f"ALTER TABLE {VERSION_TABLE} ADD COLUMN closure_token char(32) NOT NULL DEFAULT ''")
        schema_editor.execute(f"UPDATE {VERSION_TABLE} SET closure_token = lower(hex(randomblob(16)))")
    else:
        raise RuntimeError("Genre closures require PostgreSQL or SQLite")


def drop_column(apps, schema_editor):
    schema_editor.execute(f"ALTER TABLE {VERSION_TABLE} DROP COLUMN closure_token")


def install(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        schema_editor.execute(POSTGRES_FUNCTION)
        for table in TRACKED:
            schema_editor.execute(
                f"CREATE TRIGGER {TRIGGER} AFTER INSERT OR {_update_event(table)} OR DELETE OR TRUNCATE "
                f"ON {table} FOR EACH STATEMENT EXECUTE FUNCTION {TRIGGER}();"
            )
    elif vendor == "sqlite":
        for table in TRACKED:
            for name, event in (("insert", "INSERT"), ("update", _update_event(table)), ("delete", "DELETE")):
                schema_editor.execute(
                    f"CREATE TRIGGER {TRIGGER}_{table}_{name} AFTER {event} ON {table} BEGIN "
                    "UPDATE grow_genre_tree_version SET closure_token = lower(hex(randomblob(16))) WHERE id = 1; END;"
                )
    else:
        raise RuntimeError("Genre closures require PostgreSQL or SQLite")


def uninstall(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        for table in TRACKED:
            schema_editor.execute(f"DROP TRIGGER {TRIGGER} ON {table}")
        schema_editor.execute(f"DROP FUNCTION {TRIGGER}()")
    else:
        for table in TRACKED:
            for name in ("insert", "update", "delete"):
                schema_editor.execute(f"DROP TRIGGER {TRIGGER}_{table}_{name}")


class Migration(migrations.Migration):
    # The kit's later graph migrations remake their tables on SQLite, which would drop triggers installed earlier.
    dependencies = [
        ("grow", "0178_genre_classification_parent"),
        ("the_music_tree_genre_kit", "0027_graph_contract_6"),
    ]
    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="genretreeversion",
                    name="closure_token",
                    field=models.UUIDField(default=uuid.uuid4),
                    preserve_default=False,
                ),
            ],
            database_operations=[migrations.RunPython(add_column, drop_column)],
        ),
        migrations.RunPython(install, uninstall),
    ]
