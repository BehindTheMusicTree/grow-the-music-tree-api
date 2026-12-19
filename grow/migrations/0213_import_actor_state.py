"""Expose the import audit column `user_id` as `actor_id` (#898), keeping the physical column for now.

The value is the authenticated admin who committed an import, or null for the pipeline service principal. It
attributes an import and does not own the catalogue rows it writes. This is a state-only rename: `build-and-deploy`
runs migrations before it replaces the containers, so a physical rename here would break the previous release
during the overlap and on rollback. The physical rename is a later migration, run once no process reads `user_id`.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0212_track_gate_without_genre"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RenameField(model_name="bulkimportrun", old_name="user_id", new_name="actor_id"),
                migrations.AlterField(
                    model_name="bulkimportrun",
                    name="actor_id",
                    field=models.IntegerField(null=True, db_column="user_id"),
                ),
                migrations.RenameField(model_name="importattempt", old_name="user_id", new_name="actor_id"),
                migrations.AlterField(
                    model_name="importattempt",
                    name="actor_id",
                    field=models.IntegerField(null=True, db_column="user_id"),
                ),
            ],
        ),
    ]
