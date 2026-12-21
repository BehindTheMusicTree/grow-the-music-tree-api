"""#914: gives each place anchoring that 0221 copied from a regional anchoring its own decision id.

0221 copied the regional row's decision_id into the new place_anchorings row. Both lists take part in graph-wide decision
uniqueness, so the curation export answered 409. Only those copies change; the frozen regional rows keep their ids. The new
id is derived from the item, the overview and the place, so backwards restores the copied id exactly. The region map is not
read: it can change between deploys, and only 0221 can have produced a pair this migration accepts. Frozen copies of the
logic, so later code changes do not move it.
"""

from collections import Counter, defaultdict

from django.db import migrations

KEY_SEPARATOR = "\t"
# The curation write lock of grow.curation.rows, frozen here with the rest of this migration.
WRITE_LOCK_ID = 0x63757261
SOURCE_LIST = "regional_anchorings"
TARGET_LIST = "place_anchorings"
REPAIR_PREFIX = "grow-914:"


def _same_origin(regional, place) -> bool:
    return (
        regional.key.split(KEY_SEPARATOR, 1)[0] == place.key.split(KEY_SEPARATOR, 1)[0]
        and regional.values.get("decision_source") == place.values.get("decision_source")
        and regional.reason == place.reason
    )


def _is_copy(regional, place) -> bool:
    return regional.values.get("decision_id") == place.values.get("decision_id") and _same_origin(regional, place)


def _repaired_id(regional, place) -> str:
    # The overview and place keep their own separator-free segments, so the id can be rebuilt but is never parsed back.
    item, overview = regional.key.split(KEY_SEPARATOR, 1)
    _, place_id = place.key.split(KEY_SEPARATOR, 1)
    return f"{REPAIR_PREFIX}{item}:{overview}:{place_id}"


def _copies(apps) -> list[tuple[object, object]]:
    """(regional row, place row) for each anchoring decision id 0221 duplicated. Any other shared id stops the migration."""
    Entry = apps.get_model("grow", "CurationEntry")
    groups = defaultdict(list)
    for row in Entry.objects.filter(list_name__in=[SOURCE_LIST, TARGET_LIST]):
        if row.values.get("decision_id"):
            groups[row.values["decision_id"]].append(row)
    shared = {decision: group for decision, group in groups.items() if len(group) > 1}
    copies = []
    for decision, group in sorted(shared.items()):
        regional = [row for row in group if row.list_name == SOURCE_LIST]
        place = [row for row in group if row.list_name == TARGET_LIST]
        if len(regional) != 1 or len(place) != 1 or not _is_copy(regional[0], place[0]):
            keys = ", ".join(f"{row.list_name} {row.key}" for row in group)
            raise RuntimeError(
                f"decision {decision} is shared by {keys}: not a copy 0221 made; nothing was changed. "
                "reconcile the data by hand before migrating"
            )
        copies.append((regional[0], place[0]))
    return copies


def forwards(apps, schema_editor):
    Entry = apps.get_model("grow", "CurationEntry")
    EdgeRule = apps.get_model("grow", "GenreEdgeRule")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [WRITE_LOCK_ID])
    copies = _copies(apps)
    if not copies:
        return
    new_ids = {place.pk: _repaired_id(regional, place) for regional, place in copies}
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
    """Restores the copied id only where the repaired id is the one this migration derives from a regional row that still
    matches the place (item, overview, place, provenance, reason). Refuses without changing anything otherwise."""
    Entry = apps.get_model("grow", "CurationEntry")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [WRITE_LOCK_ID])
    repaired = list(Entry.objects.filter(list_name=TARGET_LIST, values__decision_id__startswith=REPAIR_PREFIX))
    if not repaired:
        return
    regional = list(Entry.objects.filter(list_name=SOURCE_LIST))
    restorations = []
    claimed = Counter()
    for place in repaired:
        candidates = [
            row
            for row in regional
            if row.values.get("decision_id")
            and _same_origin(row, place)
            and _repaired_id(row, place) == place.values["decision_id"]
        ]
        if len(candidates) != 1:
            raise RuntimeError(
                f"place anchoring {place.key} no longer matches its regional copy or has an edited decision id: "
                "nothing was changed"
            )
        claimed[candidates[0].pk] += 1
        restorations.append((place, candidates[0].values["decision_id"]))
    if any(count > 1 for count in claimed.values()):
        raise RuntimeError("a regional anchoring is copied by several place anchorings: nothing was changed")
    for place, original in restorations:
        Entry.objects.filter(pk=place.pk).update(values={**place.values, "decision_id": original})


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0221_place_anchorings_from_regional"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
