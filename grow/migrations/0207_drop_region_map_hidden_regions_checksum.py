import gzip
import json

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
    if snapshot.hidden_regions_checksum == snapshot.checksum:
        raise RuntimeError(f"snapshot {snapshot.checksum} repeats its checksum as the hidden regions file")
    expected = {snapshot.checksum} | ({snapshot.hidden_regions_checksum} - {None})
    if stored != expected:
        raise RuntimeError(f"stored region map files {sorted(stored)} differ from snapshot files {sorted(expected)}")


def _restore_hidden_checksum(apps, schema_editor):
    """Put back the separate hidden regions file as the snapshot's `hidden_regions_checksum`. Refuse when the stored
    files cannot say which one it was: the previous readers need the index and at most one other file."""
    Snapshot = apps.get_model("grow", "RegionMapSnapshot")
    RegionMapFile = apps.get_model("grow", "RegionMapFile")
    for snapshot in Snapshot.objects.all():
        index = RegionMapFile.objects.filter(sha256=snapshot.checksum).values_list("body", flat=True).first()
        if index is None:
            raise RuntimeError(f"snapshot {snapshot.checksum} has no stored index: cannot reverse 0206")
        if json.loads(gzip.decompress(bytes(index))).get("schemaVersion") == 2:
            raise RuntimeError(
                "the latest region map is version 2, which the previous readers cannot serve: restore the version 1 "
                "index and hidden regions file from the operator backup before reversing 0207 "
                "(docs/operations/region-map-v1-rollback.md)"
            )
        others = list(RegionMapFile.objects.exclude(sha256=snapshot.checksum).values_list("sha256", flat=True))
        if len(others) > 1:
            raise RuntimeError(f"expected at most one file besides the index, found {len(others)}: cannot reverse 0206")
        if others:
            snapshot.hidden_regions_checksum = others[0]
            snapshot.save(update_fields=["hidden_regions_checksum"])


class Migration(migrations.Migration):

    dependencies = [
        ("grow", "0206_artist_selection_counts"),
    ]

    operations = [
        migrations.RunPython(_check_then_forget, _restore_hidden_checksum),
        migrations.RemoveField(
            model_name="regionmapsnapshot",
            name="hidden_regions_checksum",
        ),
    ]
