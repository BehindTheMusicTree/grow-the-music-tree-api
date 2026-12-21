"""#914: gives each place anchoring that 0221 copied from a regional anchoring its own decision id.

0221 copied the regional row's decision_id into the new place_anchorings row. Both lists take part in graph-wide decision
uniqueness, so the curation export answered 409. Only those copies change; the frozen regional rows keep their ids. The new
id is derived from the item and place, so backwards restores the copied id exactly. Frozen copies of the logic, so later
code changes do not move it.
"""

import gzip
import json
from collections import Counter, defaultdict

from django.db import migrations

KEY_SEPARATOR = "\t"
# The curation write lock of grow.curation.rows, frozen here with the rest of this migration.
WRITE_LOCK_ID = 0x63757261
SOURCE_LIST = "regional_anchorings"
TARGET_LIST = "place_anchorings"
PROVENANCE = ("decision_id", "decision_source")
REPAIR_PREFIX = "grow-914:"


def _places_by_overview(apps) -> dict[str, list[str]]:
    Snapshot = apps.get_model("grow", "RegionMapSnapshot")
    RegionMapFile = apps.get_model("grow", "RegionMapFile")
    snapshot = Snapshot.objects.first()
    if snapshot is None:
        raise RuntimeError("place anchorings copied from regional anchorings need a region map snapshot to repair")
    body = RegionMapFile.objects.filter(pk=snapshot.checksum).values_list("body", flat=True).first()
    if body is None:
        raise RuntimeError(f"region map index {snapshot.checksum} has a snapshot but no stored file")
    index = json.loads(gzip.decompress(bytes(body)))
    places: dict[str, list[str]] = {}
    for region in index["regions"]:
        if region.get("overviewItemId"):
            places.setdefault(region["overviewItemId"], []).append(region["id"])
    return places


def _is_copy(regional, place, places) -> bool:
    item, overview = regional.key.split(KEY_SEPARATOR, 1)
    place_item, place_id = place.key.split(KEY_SEPARATOR, 1)
    return (
        item == place_item
        and places.get(overview, []) == [place_id]
        and all(regional.values.get(name) == place.values.get(name) for name in PROVENANCE)
        and regional.reason == place.reason
    )


def _copies(apps) -> list[tuple[object, object]]:
    """(regional row, place row) for each anchoring decision id 0221 duplicated. Any other shared id stops the migration."""
    Entry = apps.get_model("grow", "CurationEntry")
    groups = defaultdict(list)
    for row in Entry.objects.filter(list_name__in=[SOURCE_LIST, TARGET_LIST]):
        if row.values.get("decision_id"):
            groups[row.values["decision_id"]].append(row)
    shared = {decision: group for decision, group in groups.items() if len(group) > 1}
    if not shared:
        return []
    places = _places_by_overview(apps)
    copies = []
    for decision, group in sorted(shared.items()):
        regional = [row for row in group if row.list_name == SOURCE_LIST]
        place = [row for row in group if row.list_name == TARGET_LIST]
        if len(regional) != 1 or len(place) != 1 or not _is_copy(regional[0], place[0], places):
            keys = ", ".join(f"{row.list_name} {row.key}" for row in group)
            raise RuntimeError(
                f"decision {decision} is shared by {keys}: not a copy 0221 made; nothing was changed. "
                "reconcile the data by hand before migrating"
            )
        copies.append((regional[0], place[0]))
    return copies


def _repaired_id(place) -> str:
    return f"{REPAIR_PREFIX}{place.key.replace(KEY_SEPARATOR, ':')}"


def forwards(apps, schema_editor):
    Entry = apps.get_model("grow", "CurationEntry")
    EdgeRule = apps.get_model("grow", "GenreEdgeRule")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [WRITE_LOCK_ID])
    copies = _copies(apps)
    if not copies:
        return
    new_ids = {place.pk: _repaired_id(place) for _, place in copies}
    taken = {
        values["decision_id"] for values in Entry.objects.values_list("values", flat=True) if values.get("decision_id")
    }
    taken |= set(EdgeRule.objects.values_list("decision_id", flat=True))
    counts = Counter(new_ids.values())
    clashes = sorted(new for new in counts if new in taken or counts[new] > 1)
    if clashes:
        raise RuntimeError(f"repaired decision ids already in use: {', '.join(clashes)}: nothing was changed")
    for _, place in copies:
        Entry.objects.filter(pk=place.pk).update(values={**place.values, "decision_id": new_ids[place.pk]})


def backwards(apps, schema_editor):
    """Restores the copied id only where the repaired id is the one this migration derives and the regional row it was
    copied from still proves it. Refuses without changing anything otherwise."""
    Entry = apps.get_model("grow", "CurationEntry")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [WRITE_LOCK_ID])
    repaired = list(Entry.objects.filter(list_name=TARGET_LIST, values__decision_id__startswith=REPAIR_PREFIX))
    if not repaired:
        return
    places = _places_by_overview(apps)
    regional = list(Entry.objects.filter(list_name=SOURCE_LIST))
    restorations = []
    for place in repaired:
        if place.values["decision_id"] != _repaired_id(place):
            raise RuntimeError(f"place anchoring {place.key} has an edited decision id: nothing was changed")
        place_item, place_id = place.key.split(KEY_SEPARATOR, 1)
        sources = [
            row
            for row in regional
            if row.key.split(KEY_SEPARATOR, 1)[0] == place_item
            and places.get(row.key.split(KEY_SEPARATOR, 1)[1], []) == [place_id]
        ]
        if (
            len(sources) != 1
            or not sources[0].values.get("decision_id")
            or sources[0].values.get("decision_source") != place.values.get("decision_source")
            or sources[0].reason != place.reason
        ):
            raise RuntimeError(f"place anchoring {place.key} no longer matches its regional copy: nothing was changed")
        restorations.append((place, sources[0].values["decision_id"]))
    for place, original in restorations:
        Entry.objects.filter(pk=place.pk).update(values={**place.values, "decision_id": original})


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0221_place_anchorings_from_regional"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
