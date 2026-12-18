"""Make the operation of each genre_merges rule explicit (#861): `replace` hands the source's stable id to the target,
`merge` keeps the target's id and redirects the source's to it.

A rule takes its operation from REVIEWED_MERGE_OPERATIONS only. The id a source carries says nothing about the curator's
intent, so no rule is classified by its prefix or its ids; a rule missing from the mapping stops the migration, and the
migration runs again once its decision is recorded there.
"""

from django.db import migrations

LIST_NAME = "genre_merges"
KEY_SEPARATOR = "\t"

REVIEWED_MERGE_OPERATIONS: dict[tuple[str, str], str] = {}
"""(source identity, target identity) -> operation, from the read-only staging preflight of the rules. Empty until
that review is recorded: a deploy with unreviewed rules fails here rather than guessing."""


def forwards(apps, schema_editor):
    Entry = apps.get_model("grow", "CurationEntry")
    to_write, unreviewed = [], []
    for rule in Entry.objects.filter(list_name=LIST_NAME).order_by("key"):
        if "operation" in rule.values:
            continue
        source, target = rule.key.split(KEY_SEPARATOR, 1)
        operation = REVIEWED_MERGE_OPERATIONS.get((source, target))
        if operation is None:
            unreviewed.append(rule.key)
        else:
            to_write.append((rule, operation))
    if unreviewed:
        raise RuntimeError(f"genre_merges rules need a reviewed operation before migrating: {', '.join(unreviewed)}")
    for rule, operation in to_write:
        rule.values = {**rule.values, "operation": operation}
        rule.save(update_fields=["values"])


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0208_region_parent_overrides_curation_list"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
