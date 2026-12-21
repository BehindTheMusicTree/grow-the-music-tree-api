"""#910: each regional anchoring (item, overview) becomes a place anchoring (item, place), and the item's classification to
the overview is prohibited, so the overview edge stays descriptive and does not make the item regional.

The region map gives each overview its place: exactly one, or the migration stops (a curator then decides). The
original `regional_anchorings` rows stay, frozen. Frozen copies of the logic, so later code changes do not move it.
"""

import gzip
import json

from django.db import migrations

KEY_SEPARATOR = "\t"
SOURCE_LIST = "regional_anchorings"
TARGET_LIST = "place_anchorings"
PROVENANCE = ("decision_id", "decision_source")
DECISION_PREFIX = "grow-910:"
REASON = (
    "Migrated from regional_anchorings (#910): the overview edge stays descriptive and does not make the item regional"
)


def _places_by_overview(apps) -> dict[str, list[str]]:
    Snapshot = apps.get_model("grow", "RegionMapSnapshot")
    RegionMapFile = apps.get_model("grow", "RegionMapFile")
    snapshot = Snapshot.objects.first()
    if snapshot is None:
        raise RuntimeError("regional_anchorings rows need a region map snapshot to migrate")
    body = RegionMapFile.objects.filter(pk=snapshot.checksum).values_list("body", flat=True).first()
    if body is None:
        raise RuntimeError(f"region map index {snapshot.checksum} has a snapshot but no stored file")
    index = json.loads(gzip.decompress(bytes(body)))
    places: dict[str, list[str]] = {}
    for region in index["regions"]:
        if region.get("overviewItemId"):
            places.setdefault(region["overviewItemId"], []).append(region["id"])
    return places


def forwards(apps, schema_editor):
    Entry = apps.get_model("grow", "CurationEntry")
    EdgeRule = apps.get_model("grow", "GenreEdgeRule")
    rows = list(Entry.objects.filter(list_name=SOURCE_LIST).order_by("key"))
    if not rows:
        return
    places = _places_by_overview(apps)
    for row in rows:
        item, overview = row.key.split(KEY_SEPARATOR, 1)
        found = places.get(overview, [])
        if not found:
            raise RuntimeError(
                f"regional_anchorings {item} -> {overview}: overview {overview} has no place in the region map"
            )
        if len(found) > 1:
            raise RuntimeError(
                f"regional_anchorings {item} -> {overview}: overview {overview} has several places: {', '.join(sorted(found))}"
            )
        (place,) = found
        Entry.objects.create(
            list_name=TARGET_LIST,
            key=f"{item}{KEY_SEPARATOR}{place}",
            values={name: row.values[name] for name in PROVENANCE if name in row.values},
            reason=row.reason,
        )
        existing = EdgeRule.objects.filter(relation="classification", item_id=item, target_item_id=overview)
        if existing.filter(action="prohibit").exists():
            continue
        if existing.exists():
            raise RuntimeError(
                f"regional_anchorings {item} -> {overview}: a classification rule already asserts this edge; "
                "review it before migrating"
            )
        EdgeRule.objects.create(
            relation="classification",
            item_id=item,
            target_item_id=overview,
            action="prohibit",
            decision_id=f"{DECISION_PREFIX}{item}:{overview}",
            reason=REASON,
        )


def backwards(apps, schema_editor):
    Entry = apps.get_model("grow", "CurationEntry")
    EdgeRule = apps.get_model("grow", "GenreEdgeRule")
    Entry.objects.filter(list_name=TARGET_LIST).delete()
    EdgeRule.objects.filter(decision_id__startswith=DECISION_PREFIX).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0220_place_anchor_choices"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
