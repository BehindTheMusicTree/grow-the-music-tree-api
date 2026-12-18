import django.db.models.deletion
from django.db import migrations, models

INDEX = models.Index(fields=["node", "dataset", "track"], name="graph_attribution_node_cover")
# Mostly insert-only: the default insert threshold (20 % of 16 M rows) leaves the visibility map stale
# for weeks, and an index-only scan then falls back to heap fetches.
AUTOVACUUM = "autovacuum_vacuum_scale_factor = 0.01, autovacuum_vacuum_insert_scale_factor = 0.01"


# Plain CREATE/DROP INDEX blocks writes on the 16M-row attribution table; CONCURRENTLY doesn't.
# SQLite (tests) has no concurrent variant and keeps its plain FK index.
# IF [NOT] EXISTS: a concurrent build killed mid-way leaves an INVALID index, so a re-run drops it first.
def add_index(apps, schema_editor):
    attribution = apps.get_model("the_music_tree_genre_kit", "GenreGraphAttribution")
    if schema_editor.connection.vendor != "postgresql":
        schema_editor.add_index(attribution, INDEX)
        return
    quote = schema_editor.quote_name
    table = quote(attribution._meta.db_table)
    schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {quote(INDEX.name)}")
    schema_editor.execute(
        f"CREATE INDEX CONCURRENTLY {quote(INDEX.name)} ON {table} (node_id, dataset_id, track_id)"
    )
    schema_editor.execute(f"ALTER TABLE {table} SET ({AUTOVACUUM})")


# The (node_id, ...) index serves every node_id lookup, so the plain FK index is dead write overhead.
def drop_fk_index(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    attribution = apps.get_model("the_music_tree_genre_kit", "GenreGraphAttribution")
    with schema_editor.connection.cursor() as cursor:
        constraints = schema_editor.connection.introspection.get_constraints(cursor, attribution._meta.db_table)
    for name, info in constraints.items():
        if info["columns"] == ["node_id"] and info["index"] and not info["unique"] and not info["primary_key"]:
            schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {schema_editor.quote_name(name)}")


class Migration(migrations.Migration):
    atomic = False

    dependencies = [("the_music_tree_genre_kit", "0028_graph_contract_7")]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[migrations.AddIndex(model_name="genregraphattribution", index=INDEX)],
            database_operations=[migrations.RunPython(add_index, migrations.RunPython.noop)],
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterField(
                    model_name="genregraphattribution",
                    name="node",
                    field=models.ForeignKey(
                        db_index=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="attributions",
                        to="the_music_tree_genre_kit.genregraphnode",
                    ),
                ),
            ],
            database_operations=[migrations.RunPython(drop_fk_index, migrations.RunPython.noop)],
        ),
    ]
