"""Graph contract 8: an overview is umbrella exactly when it has a member, and has no overview type.

Contract 7 stored ``overviewType`` and ``overviewProvenance`` on overviews and flagged a childless ``current`` overview
as umbrella. Contract 8 drops both fields and derives ``isUmbrella`` from membership alone. Revisions are converted in
place, then the dataset and node columns they feed (``contract_version``, ``is_umbrella``) are resynced from each
current revision. Reversing restores every overview as ``historical``: the original types are lost. The migration is
self-contained: it does not import the graph package, whose contract keeps moving.
"""

from django.db import migrations

P = "the_music_tree_genre_kit_"
REVISION_TABLE = P + "genregraphrevision"
REVISION_GUARD = "genregraphrevision_immutable_update"
REVERSE_PROVENANCE = {
    "decisionId": "migration:0032-reverse",
    "source": "the-music-tree-genre-kit",
    "rationale": "Contract 8 has no overview type; restored as historical",
}


def to_v8(payload):
    if payload.get("contractVersion") != 7:
        return None
    overviews = {node["id"] for node in payload["nodes"] if node["isOverview"]}
    members = {r["parentId"] for r in payload["relations"] if r["type"] == "classification"} & overviews
    nodes = []
    for node in payload["nodes"]:
        if node["isOverview"]:
            node = {key: value for key, value in node.items() if key not in ("overviewType", "overviewProvenance")}
            node["isUmbrella"] = node["id"] in members
        nodes.append(node)
    return {**payload, "contractVersion": 8, "nodes": nodes}


def to_v7(payload):
    if payload.get("contractVersion") != 8:
        return None
    nodes = [
        {**node, "overviewType": "historical", "overviewProvenance": REVERSE_PROVENANCE} if node["isOverview"] else node
        for node in payload["nodes"]
    ]
    return {**payload, "contractVersion": 7, "nodes": nodes}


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
    # Payloads weigh several MB each: fetch one at a time instead of the default 2000-row chunks.
    for row in model.objects.using(alias).only("pk", "payload").iterator(chunk_size=1):
        if (converted := convert(row.payload)) is not None:
            model.objects.using(alias).filter(pk=row.pk).update(payload=converted)


def _convert(apps, schema_editor, convert):
    alias = schema_editor.connection.alias
    revision_model = apps.get_model("the_music_tree_genre_kit", "GenreGraphRevision")
    _without_revision_guard(schema_editor, lambda: _rewrite(revision_model, alias, convert))
    dataset_model = apps.get_model("the_music_tree_genre_kit", "GenreGraphDataset")
    node_model = apps.get_model("the_music_tree_genre_kit", "GenreGraphNode")
    for dataset in dataset_model.objects.using(alias).iterator():
        payload = revision_model.objects.using(alias).get(revision=dataset.revision).payload
        dataset.contract_version = payload["contractVersion"]
        dataset.save(update_fields=["contract_version"])
        flags = {node["id"]: node.get("isUmbrella", False) for node in payload["nodes"]}
        nodes = [node for node in node_model.objects.using(alias).filter(dataset=dataset) if node.identity in flags]
        for node in nodes:
            node.is_umbrella = flags[node.identity]
        node_model.objects.using(alias).bulk_update(nodes, ["is_umbrella"], batch_size=1000)


def payloads_forward(apps, schema_editor):
    _convert(apps, schema_editor, to_v8)


def payloads_backward(apps, schema_editor):
    _convert(apps, schema_editor, to_v7)


class Migration(migrations.Migration):
    dependencies = [
        ("the_music_tree_genre_kit", "0031_trackplaylistrel_genre_track_idx"),
    ]

    operations = [
        migrations.RunPython(payloads_forward, payloads_backward),
    ]
