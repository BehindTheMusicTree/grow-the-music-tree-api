"""Dataset metadata moves to columns; the payload is kept only in ``GenreGraphRevision``.

Every request read the 6.5 MB ``payload`` just to check the contract version.
"""

from datetime import datetime

from django.db import migrations, models

DATASET = "the_music_tree_genre_kit_genregraphdataset"
REVISION = "the_music_tree_genre_kit_genregraphrevision"
DROP_PAYLOAD = f'ALTER TABLE "{DATASET}" DROP COLUMN "payload"'
# A plain RemoveField reverses to a NOT NULL column without a value, which fails once a row exists.
RESTORE_PAYLOAD = [
    f'ALTER TABLE "{DATASET}" ADD COLUMN "payload" jsonb NULL',
    f'UPDATE "{DATASET}" d SET payload = r.payload FROM "{REVISION}" r WHERE r.revision = d.revision',
    f'ALTER TABLE "{DATASET}" ALTER COLUMN "payload" SET NOT NULL',
]


def backfill(apps, schema_editor):
    dataset_model = apps.get_model("the_music_tree_genre_kit", "GenreGraphDataset")
    revision_model = apps.get_model("the_music_tree_genre_kit", "GenreGraphRevision")
    node_model = apps.get_model("the_music_tree_genre_kit", "GenreGraphNode")
    for dataset in dataset_model.objects.all():
        current = revision_model.objects.filter(dataset=dataset, revision=dataset.revision).first()
        if current is None or current.payload != dataset.payload:
            raise RuntimeError(f"dataset {dataset.key}: current revision archive missing or different")
        dataset.contract_version = dataset.payload["contractVersion"]
        dataset.curation_exported_on = datetime.fromisoformat(dataset.payload["curationExportedOn"])
        dataset.save(update_fields=["contract_version", "curation_exported_on"])
        flags = {node["id"]: node["isOverview"] for node in dataset.payload["nodes"]}
        nodes = list(node_model.objects.filter(dataset=dataset))
        missing = {node.identity for node in nodes} - flags.keys()
        if missing:
            # Inactive nodes: take the flag of the newest revision that still contains them.
            history = revision_model.objects.filter(dataset=dataset).order_by("-created_at")
            for revision in history.iterator():
                for node in revision.payload["nodes"]:
                    if node["id"] in missing:
                        flags[node["id"]] = node["isOverview"]
                        missing.discard(node["id"])
                if not missing:
                    break
        if missing:
            raise RuntimeError(f"dataset {dataset.key}: no overview flag for {sorted(missing)}")
        for node in nodes:
            node.is_overview = flags[node.identity]
        node_model.objects.bulk_update(nodes, ["is_overview"], batch_size=1000)


class Migration(migrations.Migration):
    dependencies = [("the_music_tree_genre_kit", "0029_graph_attribution_node_cover")]

    operations = [
        migrations.AddField(
            "genregraphdataset", "contract_version", models.PositiveSmallIntegerField(null=True)
        ),
        migrations.AddField("genregraphdataset", "curation_exported_on", models.DateTimeField(null=True)),
        migrations.AddField("genregraphnode", "is_overview", models.BooleanField(null=True)),
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AlterField("genregraphdataset", "contract_version", models.PositiveSmallIntegerField()),
        migrations.AlterField("genregraphdataset", "curation_exported_on", models.DateTimeField()),
        migrations.AlterField("genregraphnode", "is_overview", models.BooleanField()),
        migrations.SeparateDatabaseAndState(
            state_operations=[migrations.RemoveField("genregraphdataset", "payload")],
            database_operations=[migrations.RunSQL(DROP_PAYLOAD, reverse_sql=RESTORE_PAYLOAD)],
        ),
    ]
