"""Rename the import audit column `user_id` to `actor_id` on the bulk import run and attempt tables.

The value is the authenticated admin who committed an import, or null for the pipeline service principal. It
attributes an import; it does not own the catalogue rows it writes (#898). A rename keeps every existing value and
keeps legacy nulls unknown, with no backfill.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0212_track_gate_without_genre"),
    ]

    operations = [
        migrations.RenameField(
            model_name="bulkimportrun",
            old_name="user_id",
            new_name="actor_id",
        ),
        migrations.RenameField(
            model_name="importattempt",
            old_name="user_id",
            new_name="actor_id",
        ),
    ]
