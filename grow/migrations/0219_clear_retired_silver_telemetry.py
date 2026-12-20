"""Clear the step telemetry of runs that carry a retired Silver layout.

The `legacy_silver` variant and the `building_wikidata_silver` stage were removed from the telemetry contract (#783).
Those snapshots no longer validate, and the frontend parses every run it lists, so one of them breaks the whole page.
Telemetry is informational: a cleared run keeps its status, timestamps and error. The `split_silver` variant and the
current stages are left as they are.

The reverse direction is a no-op. Cleared telemetry is not reconstructed, and restoring the code does not restore it.
"""

from django.db import migrations
from django.db.models import Q


def clear_retired_telemetry(apps, schema_editor):
    runs = apps.get_model("grow", "PipelineRunRequest")
    runs.objects.using(schema_editor.connection.alias).filter(
        Q(step_telemetry__variant="legacy_silver")
        | Q(step_telemetry__wikidata__contains=[{"stage": "building_wikidata_silver"}])
    ).update(step_telemetry=None)


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0218_drop_catalogue_owner_columns"),
    ]

    operations = [
        migrations.RunPython(clear_retired_telemetry, migrations.RunPython.noop),
    ]
