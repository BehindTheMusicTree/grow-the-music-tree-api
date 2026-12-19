"""Attribute imports with a new `actor_id` column; the legacy `user_id` column stays until a contract migration (#898).

`user_id` was always null: the catalogue owner of every import was unset. The new column carries the authenticated
admin who committed a run, or null for the pipeline. Legacy nulls stay unknown, with no backfill.

The legacy column is only removed from the model state here and dropped by a later contract migration, once no process
reads it. Until then, a previous release keeps reading `user_id` as the catalogue owner: writing the actor into it
during the overlap of a deployment would make that release import into a private catalogue.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0212_track_gate_without_genre"),
    ]

    operations = [
        migrations.AddField(
            model_name="bulkimportrun",
            name="actor_id",
            field=models.IntegerField(null=True),
        ),
        migrations.AddField(
            model_name="importattempt",
            name="actor_id",
            field=models.IntegerField(null=True),
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveField(model_name="bulkimportrun", name="user_id"),
                migrations.RemoveField(model_name="importattempt", name="user_id"),
            ],
        ),
    ]
