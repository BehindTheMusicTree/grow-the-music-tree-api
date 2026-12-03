"""Project the genre closures between canonical genres, keyed by the ancestor's playlist.

Genre summaries joined the graph access, node, genre and playlist tables per request; the projection is written at
graph publication instead (`grow.genre_graph.closure_projection`). Its writes bump `closure_token` like the sources
of migration 0179, so a closure cache never outlives a projection change.
"""

import django.db.models.deletion
from django.db import migrations, models

TABLE = "grow_genre_closure"
TRIGGER = "bump_genre_closure_version"
DATASET_KEY = "grow"

# Frozen copy of `grow.genre_graph.closure_projection.PROJECT_SQL`.
PROJECT_SQL = """
    INSERT INTO grow_genre_closure (playlist_id, ancestor_id, scope, descendant_id)
    SELECT cp.playlist_id, ac.uuid, a.scope, dc.uuid
    FROM the_music_tree_genre_kit_genregraphaccess a
    JOIN the_music_tree_genre_kit_genregraphnode an ON an.id = a.ancestor_id AND an.is_active
    JOIN the_music_tree_genre_kit_genregraphnode dn ON dn.id = a.descendant_id AND dn.is_active
    JOIN grow_criteria ac ON ac.graph_node_id = a.ancestor_id AND ac.user_id IS NULL
    JOIN grow_criteria_playlist cp ON cp.criteria_id = ac.uuid
    JOIN grow_criteria dc ON dc.graph_node_id = a.descendant_id AND dc.user_id IS NULL
    WHERE a.dataset_id = %s AND (ac.tree_name = 'global' OR a.scope = 'extended')
"""


def install(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        # The function was created by migration 0179.
        schema_editor.execute(
            f"CREATE TRIGGER {TRIGGER} AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE "
            f"ON {TABLE} FOR EACH STATEMENT EXECUTE FUNCTION {TRIGGER}();"
        )
    elif vendor == "sqlite":
        for name, event in (("insert", "INSERT"), ("update", "UPDATE"), ("delete", "DELETE")):
            schema_editor.execute(
                f"CREATE TRIGGER {TRIGGER}_{TABLE}_{name} AFTER {event} ON {TABLE} BEGIN "
                "UPDATE grow_genre_tree_version SET closure_token = lower(hex(randomblob(16))) WHERE id = 1; END;"
            )
    else:
        raise RuntimeError("Genre closures require PostgreSQL or SQLite")
    schema_editor.execute(PROJECT_SQL, [DATASET_KEY])


def uninstall(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(f"DROP TRIGGER {TRIGGER} ON {TABLE}")
    else:
        for name in ("insert", "update", "delete"):
            schema_editor.execute(f"DROP TRIGGER {TRIGGER}_{TABLE}_{name}")


class Migration(migrations.Migration):

    dependencies = [
        ('grow', '0179_genre_closure_token'),
    ]

    operations = [
        migrations.CreateModel(
            name='GenreClosure',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('scope', models.CharField(max_length=16)),
                ('ancestor', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='+', to='grow.criteria')),
                ('descendant', models.ForeignKey(db_index=False, on_delete=django.db.models.deletion.CASCADE, related_name='+', to='grow.criteria')),
                ('playlist', models.ForeignKey(db_index=False, on_delete=django.db.models.deletion.CASCADE, related_name='+', to='grow.criteriaplaylist')),
            ],
            options={
                'db_table': 'grow_genre_closure',
                'constraints': [models.UniqueConstraint(fields=('playlist', 'scope', 'descendant'), name='genre_closure_unique')],
            },
        ),
        migrations.RunPython(install, uninstall),
    ]
