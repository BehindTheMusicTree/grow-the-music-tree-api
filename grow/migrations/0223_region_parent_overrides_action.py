from django.db import migrations

LIST_NAME = "region_parent_overrides"


def _refuse_while_rows_exist(apps, schema_editor):
    # A row stored in one column shape cannot be exported in the other (`to_row` raises `KeyError`), and a dated row
    # may call for a period split, so no conversion is automatic.
    rows = sum(
        apps.get_model("grow", model).objects.filter(list_name=LIST_NAME).count()
        for model in ("CurationEntry", "CurationReviewItem")
    )
    if rows:
        raise RuntimeError(f"{rows} {LIST_NAME} rows exist: export and delete them before migrating across 0223")


class Migration(migrations.Migration):
    dependencies = [("grow", "0222_repair_place_anchoring_decisions")]

    operations = [migrations.RunPython(_refuse_while_rows_exist, _refuse_while_rows_exist)]
