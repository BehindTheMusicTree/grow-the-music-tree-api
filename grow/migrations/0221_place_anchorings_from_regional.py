"""#910: each regional anchoring (item, overview) becomes a place anchoring (item, place), and the item's classification to
the overview is prohibited, so the overview edge stays descriptive and does not make the item regional.

The region map gives each overview its place: exactly one, or the migration stops (a curator then decides). The
original `regional_anchorings` rows stay, frozen. Frozen copies of the logic, so later code changes do not move it.
"""

import gzip
import json
from typing import Any

from django.db import migrations

KEY_SEPARATOR = "\t"
# The curation write lock of grow.curation.rows, frozen here with the rest of this migration.
WRITE_LOCK_ID = 0x63757261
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


def _migrated_state(apps, sources) -> dict[str, tuple[dict[str, Any], str]]:
    """The place anchorings forwards writes for these regional rows: key -> (provenance values, reason)."""
    places = _places_by_overview(apps)
    state = {}
    for row in sources:
        item, overview = row.key.split(KEY_SEPARATOR, 1)
        found = places.get(overview, [])
        if len(found) != 1:
            raise RuntimeError(
                f"regional_anchorings {item} -> {overview} no longer maps to one place: nothing was removed; "
                "reconcile the data by hand before reversing"
            )
        (place,) = found
        values = {name: row.values[name] for name in PROVENANCE if name in row.values}
        state[f"{item}{KEY_SEPARATOR}{place}"] = (values, row.reason)
    return state


def _created_edges(sources) -> dict[str, tuple[str, str, str, str, str]]:
    """The prohibit forwards creates for each regional row, by decision id."""
    created = {}
    for row in sources:
        item, overview = row.key.split(KEY_SEPARATOR, 1)
        created[f"{DECISION_PREFIX}{item}:{overview}"] = ("classification", item, overview, "prohibit", REASON)
    return created


def _rewritten_by_curation(apps, rules) -> set:
    """Primary keys of the rules whose `decision_id` a curation write changed while it still carried 0221's prefix.
    Each `updated` history entry keeps the state before the edit, so the rewrite stays visible after the rule is renamed."""
    ContentType = apps.get_model("contenttypes", "ContentType")
    HistoryEntry = apps.get_model("grow", "HistoryEntry")
    content_type = ContentType.objects.filter(app_label="grow", model="genreedgerule").first()
    if content_type is None or not rules:
        return set()
    entries = HistoryEntry.objects.filter(
        content_type=content_type, content_uuid__in=[rule.pk for rule in rules], action="updated"
    )
    return {
        entry.content_uuid
        for entry in entries
        if json.loads(entry.old_value or "{}").get("decision_id", "").startswith(DECISION_PREFIX)
    }


def _check_pair_prohibits(apps, edge_rule_model, sources) -> None:
    """After forwards, each regional pair carries exactly one classification prohibit (the triplet is unique): 0221's or
    one that predates it. A missing one, or one carrying 0221's reason under another decision id, is a 0221 prohibit a
    curator deleted or renamed. A prohibit that predates 0221 and was rewritten is a curator's rule, and stays; one 0221
    created and a curator rewrote, as shown by the rule's history, is refused."""
    pair_rules = []
    for row in sources:
        item, overview = row.key.split(KEY_SEPARATOR, 1)
        rule = edge_rule_model.objects.filter(relation="classification", item_id=item, target_item_id=overview).first()
        if rule is None or rule.action != "prohibit":
            raise RuntimeError(
                f"classification prohibit {item} -> {overview} is gone since 0221: nothing was removed; "
                "reconcile the data by hand before reversing"
            )
        if not rule.decision_id.startswith(DECISION_PREFIX) and rule.reason == REASON:
            raise RuntimeError(
                f"classification prohibit {item} -> {overview} was created by 0221 and renamed to {rule.decision_id}: "
                "nothing was removed; reconcile the data by hand before reversing"
            )
        pair_rules.append((item, overview, rule))
    rewritten = _rewritten_by_curation(apps, [rule for _, _, rule in pair_rules])
    for item, overview, rule in pair_rules:
        if rule.pk in rewritten and not rule.decision_id.startswith(DECISION_PREFIX):
            raise RuntimeError(
                f"classification prohibit {item} -> {overview} was created by 0221 and rewritten since as "
                f"{rule.decision_id}: nothing was removed; reconcile the data by hand before reversing"
            )


def backwards(apps, schema_editor):
    """Removes only what forwards created. Refuses without deleting anything when a place anchoring or a 0221 prohibit
    differs in any field from what forwards wrote (a curator added, removed, moved, renamed or edited one since)."""
    Entry = apps.get_model("grow", "CurationEntry")
    EdgeRule = apps.get_model("grow", "GenreEdgeRule")
    # Held until the migration's transaction ends, so no curation write lands between these reads and the deletes.
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [WRITE_LOCK_ID])
    sources = list(Entry.objects.filter(list_name=SOURCE_LIST))
    migrated = list(Entry.objects.filter(list_name=TARGET_LIST))
    expected = _migrated_state(apps, sources) if sources else {}
    actual = {row.key: (row.values, row.reason) for row in migrated}
    if len(actual) != len(migrated) or actual != expected:
        raise RuntimeError(
            "place_anchorings differ from the rows 0221 migrated: nothing was removed; "
            "reconcile the data by hand before reversing"
        )
    _check_pair_prohibits(apps, EdgeRule, sources)
    created = _created_edges(sources)
    # A pair already prohibited before 0221 gets no migrated prohibit, and it carries no 0221 decision id.
    edges = list(EdgeRule.objects.filter(decision_id__startswith=DECISION_PREFIX))
    for edge in edges:
        if created.get(edge.decision_id) != (
            edge.relation,
            edge.item_id,
            edge.target_item_id,
            edge.action,
            edge.reason,
        ):
            raise RuntimeError(
                f"classification prohibit {edge.decision_id} differs from the one 0221 created: nothing was removed; "
                "reconcile the data by hand before reversing"
            )
    Entry.objects.filter(list_name=TARGET_LIST).delete()
    EdgeRule.objects.filter(pk__in=[edge.pk for edge in edges]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0220_place_anchor_choices"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
