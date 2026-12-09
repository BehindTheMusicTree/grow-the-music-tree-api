"""Invalidate genre-tree responses when the reference graph is republished.

The tree and the genre closures read classification parents and access rows, both derived from the dataset
payload, whose ``revision`` changes on every graph write. Membership-only writes touch other columns.
"""

from importlib import import_module

from django.db import migrations

VERSION = import_module("grow.migrations.0039_genre_tree_version")
NODE = import_module("grow.migrations.0133_graph_node_tree_version")
TABLE = "the_music_tree_genre_kit_genregraphdataset"
TRACKED_TABLES = [*NODE.TRACKED_TABLES, TABLE]


def install(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        schema_editor.execute(
            "CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR UPDATE OF revision OR DELETE OR TRUNCATE "
            f"ON {TABLE} FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version();"
        )
    elif vendor == "sqlite":
        for name, event in (("insert", "INSERT"), ("update", "UPDATE OF revision"), ("delete", "DELETE")):
            schema_editor.execute(
                f"CREATE TRIGGER bump_genre_tree_version_{TABLE}_{name} AFTER {event} ON {TABLE} BEGIN "
                "UPDATE grow_genre_tree_version SET token = lower(hex(randomblob(16))) WHERE id = 1; END;"
            )
    else:
        raise RuntimeError("Reference graphs require PostgreSQL or SQLite")


def uninstall(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(f"DROP TRIGGER bump_genre_tree_version ON {TABLE}")
    else:
        for operation in ("insert", "update", "delete"):
            schema_editor.execute(f"DROP TRIGGER bump_genre_tree_version_{TABLE}_{operation}")


class Migration(migrations.Migration):
    dependencies = [("grow", "0176_genre_additions_choices")]
    operations = [migrations.RunPython(install, uninstall)]
