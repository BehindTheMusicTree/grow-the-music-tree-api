"""Graph contract 6: ``isOverview`` replaces ``kind``; an overview is regional, so every node has a state.

Datasets and revisions are converted in place so stored graphs stay loadable and restorable. The
migration is self-contained: it does not import the graph package, whose contract keeps moving.
"""

from django.db import migrations, models

P = "the_music_tree_genre_kit_"
REVISION_TABLE = P + "genregraphrevision"
REVISION_GUARD = "genregraphrevision_immutable_update"


def to_v6(payload):
    if payload.get("contractVersion") != 5:
        return None
    result = {**payload, "contractVersion": 6}
    result["nodes"] = [
        {**{k: v for k, v in node.items() if k != "kind"}, "isOverview": node["kind"] == "overview"}
        for node in payload["nodes"]
    ]
    return result


def to_v5(payload):
    if payload.get("contractVersion") != 6:
        return None
    result = {**payload, "contractVersion": 5}
    result["nodes"] = [
        {**{k: v for k, v in node.items() if k != "isOverview"}, "kind": "overview" if node["isOverview"] else "genre"}
        for node in payload["nodes"]
    ]
    return result


def _without_revision_guard(schema_editor, update):
    """Revisions are immutable (0021): lift the update trigger for this rewrite only."""
    postgresql = schema_editor.connection.vendor == "postgresql"
    schema_editor.execute(f"DROP TRIGGER {REVISION_GUARD}" + (f" ON {REVISION_TABLE}" if postgresql else ""))
    update()
    if postgresql:  # the function is kept, only the trigger is recreated
        schema_editor.execute(f"""CREATE TRIGGER {REVISION_GUARD} BEFORE UPDATE ON {REVISION_TABLE}
            FOR EACH ROW EXECUTE FUNCTION {REVISION_GUARD}()""")
    else:
        schema_editor.execute(f"""CREATE TRIGGER {REVISION_GUARD} BEFORE UPDATE ON {REVISION_TABLE}
            BEGIN SELECT RAISE(ABORT, 'Graph evidence and audit are immutable'); END""")


def _rewrite(model, alias, convert):
    for row in model.objects.using(alias).only("pk", "payload").iterator():
        if (converted := convert(row.payload)) is not None:
            model.objects.using(alias).filter(pk=row.pk).update(payload=converted)


def _convert(apps, schema_editor, convert):
    alias = schema_editor.connection.alias
    _rewrite(apps.get_model("the_music_tree_genre_kit", "GenreGraphDataset"), alias, convert)
    revision = apps.get_model("the_music_tree_genre_kit", "GenreGraphRevision")
    _without_revision_guard(schema_editor, lambda: _rewrite(revision, alias, convert))


def payloads_forward(apps, schema_editor):
    _convert(apps, schema_editor, to_v6)


def payloads_backward(apps, schema_editor):
    _convert(apps, schema_editor, to_v5)


def _set_state_not_null(schema_editor, not_null):
    # SQLite would remake the table to change nullability and drop the triggers that guard it (0017-0025), which
    # live in raw SQL outside Django's state. The model enforces NOT NULL there; PostgreSQL alters the column in place.
    if schema_editor.connection.vendor == "postgresql":
        action = "SET" if not_null else "DROP"
        schema_editor.execute(f"ALTER TABLE {P}genregraphnode ALTER COLUMN state {action} NOT NULL")


def state_not_null_forward(apps, schema_editor):
    _set_state_not_null(schema_editor, True)


def state_not_null_backward(apps, schema_editor):
    _set_state_not_null(schema_editor, False)


def states_forward(apps, schema_editor):
    node = apps.get_model("the_music_tree_genre_kit", "GenreGraphNode")
    node.objects.using(schema_editor.connection.alias).filter(state__isnull=True).update(state="regional")


def states_backward(apps, schema_editor):
    # Runs after payloads_backward, so the dataset payloads are contract 5 again and carry ``kind``.
    alias = schema_editor.connection.alias
    dataset = apps.get_model("the_music_tree_genre_kit", "GenreGraphDataset")
    node = apps.get_model("the_music_tree_genre_kit", "GenreGraphNode")
    for row in dataset.objects.using(alias).only("pk", "payload").iterator():
        overviews = [n["id"] for n in row.payload["nodes"] if n.get("kind") == "overview"]
        node.objects.using(alias).filter(dataset_id=row.pk, identity__in=overviews).update(state=None)


class Migration(migrations.Migration):
    dependencies = [
        ("the_music_tree_genre_kit", "0026_global_three_relations"),
    ]

    operations = [
        migrations.RunPython(states_forward, states_backward),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterField(model_name="genregraphnode", name="state", field=models.CharField(max_length=16))
            ],
            database_operations=[migrations.RunPython(state_not_null_forward, state_not_null_backward)],
        ),
        migrations.RunPython(payloads_forward, payloads_backward),
    ]
