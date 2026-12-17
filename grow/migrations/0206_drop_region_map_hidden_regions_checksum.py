from django.db import migrations, models


def _check_then_forget(apps, schema_editor):
    """The hidden regions file is no longer a snapshot field: the stored files already say which document it is. Refuse
    to drop the column when they disagree, so no snapshot silently loses its attachable targets."""
    Snapshot = apps.get_model("grow", "RegionMapSnapshot")
    RegionMapFile = apps.get_model("grow", "RegionMapFile")
    snapshots = list(Snapshot.objects.all())
    stored = set(RegionMapFile.objects.values_list("sha256", flat=True))
    if not snapshots:
        if stored:
            raise RuntimeError(f"region map files without a snapshot: {len(stored)}; clear them before migrating")
        return
    if len(snapshots) != 1:
        raise RuntimeError(f"expected at most one region map snapshot, found {len(snapshots)}")
    snapshot = snapshots[0]
    expected = {snapshot.checksum} | ({snapshot.hidden_regions_checksum} - {None})
    if stored != expected:
        raise RuntimeError(f"stored region map files {sorted(stored)} differ from snapshot files {sorted(expected)}")


def _restore_hidden_checksum(apps, schema_editor):
    Snapshot = apps.get_model("grow", "RegionMapSnapshot")
    RegionMapFile = apps.get_model("grow", "RegionMapFile")
    stored = list(RegionMapFile.objects.values_list("sha256", flat=True))
    for snapshot in Snapshot.objects.all():
        others = [sha for sha in stored if sha != snapshot.checksum]
        if len(others) == 1:
            snapshot.hidden_regions_checksum = others[0]
            snapshot.save(update_fields=["hidden_regions_checksum"])


class Migration(migrations.Migration):

    dependencies = [
        ("grow", "0205_genre_selection_adjustment_country_index"),
    ]

    operations = [
        migrations.RunPython(_check_then_forget, _restore_hidden_checksum),
        migrations.RemoveField(
            model_name="regionmapsnapshot",
            name="hidden_regions_checksum",
        ),
    ]
