"""Rename the `historical_country` entity kind of `entity_additions` rows to `country` (#586).

`country` is a dated kind now: a former state is a country with a time span, so the separate kind goes away.
"""

from django.db import migrations

LIST_NAME = "entity_additions"


def _rename(apps, old, new):
    Entry = apps.get_model("grow", "CurationEntry")
    for entry in Entry.objects.filter(list_name=LIST_NAME, values__entity_kind=old):
        entry.values = {**entry.values, "entity_kind": new}
        entry.save(update_fields=["values"])


def forwards(apps, schema_editor):
    _rename(apps, "historical_country", "country")


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0181_snake_case_graph_tables"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
