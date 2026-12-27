"""Rename the `admin_unit` entity kind of the entity curation lists to `subdivision` (#1009)."""

from django.db import migrations

LIST_NAMES = ("entity_additions", "entity_period_splits")


def _rename(apps, old, new):
    Entry = apps.get_model("grow", "CurationEntry")
    for entry in Entry.objects.filter(list_name__in=LIST_NAMES, values__entity_kind=old):
        entry.values = {**entry.values, "entity_kind": new}
        entry.save(update_fields=["values"])


def forwards(apps, schema_editor):
    _rename(apps, "admin_unit", "subdivision")


def backwards(apps, schema_editor):
    _rename(apps, "subdivision", "admin_unit")


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0232_song_search_title_rank_index"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
