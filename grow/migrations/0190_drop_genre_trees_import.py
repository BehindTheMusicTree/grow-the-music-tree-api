from django.db import migrations, models

GENRE_TREES_KIND = "genre_trees"
ACTIVE_STATES = ("queued", "running", "committing", "cleaning_up")


def drop_genre_trees_runs(apps, schema_editor):
    """The legacy tree import is gone: its finished runs have no reader left, and an active one cannot complete."""
    BulkImportRun = apps.get_model("grow", "BulkImportRun")
    ImportAttempt = apps.get_model("grow", "ImportAttempt")
    runs = BulkImportRun.objects.filter(kind=GENRE_TREES_KIND)
    active = ImportAttempt.objects.filter(run_id__in=runs.values("pk"), state__in=ACTIVE_STATES)
    if active.exists():
        raise RuntimeError("A genre trees import is still running; wait for it to finish before this migration.")
    runs.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0189_remove_entity_membership_overrides"),
    ]

    operations = [
        migrations.RunPython(drop_genre_trees_runs, migrations.RunPython.noop),
        migrations.DeleteModel(name="GenreTreeImportPayload"),
        migrations.AlterField(
            model_name="bulkimportrun",
            name="kind",
            field=models.TextField(
                choices=[
                    ("global_tree", "Global Tree"),
                    ("regional_tree", "Regional Tree"),
                    ("songs", "Songs"),
                    ("artists", "Artists"),
                    ("unresolved_genre_tags", "Unresolved Genre Tags"),
                    ("genealogy", "Genealogy"),
                    ("region_map", "Region Map"),
                    ("genre_graph", "Genre Graph"),
                ]
            ),
        ),
    ]
