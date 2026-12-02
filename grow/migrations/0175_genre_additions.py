import logging
import re

from django.db import migrations

logger = logging.getLogger(__name__)

NEW = "genre_additions"
GLOBAL_LIST = "global_parent_additions"
OVERVIEW_LIST = "regional_overview_additions"
IDENTITY_LIST = "local_identities"
MIGRATION_SOURCE = "grow curation migration"


def _slug(item_id):
    return re.sub(r"[^a-z0-9]+", "-", item_id.lower()).strip("-")


def forward(apps, schema_editor):
    entry_model = apps.get_model("grow", "CurationEntry")
    review_model = apps.get_model("grow", "CurationReviewItem")
    additions = {
        (list_name, e.key): e
        for list_name in (GLOBAL_LIST, OVERVIEW_LIST)
        for e in entry_model.objects.filter(list_name=list_name)
    }
    global_keys = {k for n, k in additions if n == GLOBAL_LIST}
    overview_keys = {k for n, k in additions if n == OVERVIEW_LIST}
    problems = [f"{k} is in both {GLOBAL_LIST} and {OVERVIEW_LIST}" for k in sorted(global_keys & overview_keys)]
    problems += [
        f"{GLOBAL_LIST} {k} is not a LOCAL: key: genre_additions only accepts LOCAL: keys for a non-overview item"
        for k in sorted(global_keys)
        if not k.startswith("LOCAL:")
    ]
    identities = {e.key: e for e in entry_model.objects.filter(list_name=IDENTITY_LIST)}
    for key, identity in identities.items():
        kind = identity.values.get("kind")
        if key not in global_keys | overview_keys:
            problems.append(f"{IDENTITY_LIST} {key} has no addition row: it would create a node")
        elif kind not in ("genre", "overview"):
            problems.append(f"{IDENTITY_LIST} {key} has kind {kind!r}: only genre and overview survive")
        elif (kind == "overview") != (key in overview_keys):
            problems.append(f"{IDENTITY_LIST} {key} is a {kind} but sits in the other addition list")
    decision_ids = {
        e.values.get("decision_id")
        for e in entry_model.objects.exclude(list_name__in=(GLOBAL_LIST, OVERVIEW_LIST, IDENTITY_LIST))
        if e.values.get("decision_id")
    }
    converted = {}
    for (list_name, key), entry in additions.items():
        identity = identities.get(key)
        provenance = {
            "decision_id": identity.values["decision_id"]
            if identity
            else f"migration-genre-addition-{_slug(key)}",
            "decision_source": identity.values["decision_source"] if identity else MIGRATION_SOURCE,
        }
        if provenance["decision_id"] in decision_ids:
            problems.append(f"decision id {provenance['decision_id']} of {key} is already used by another entry")
        decision_ids.add(provenance["decision_id"])
        converted[entry.pk] = {
            "is_overview": list_name == OVERVIEW_LIST,
            "label": entry.values["label"],
            **provenance,
        }
    if problems:
        raise RuntimeError("Cannot merge the addition lists into genre_additions:\n" + "\n".join(sorted(problems)))
    for identity in identities.values():
        label = identity.values.get("label")
        entry = additions[(OVERVIEW_LIST if identity.key in overview_keys else GLOBAL_LIST, identity.key)]
        if label and label != entry.values["label"] and label != _slug(identity.key.removeprefix("LOCAL:")):
            logger.warning("%s keeps the addition label %r, not the identity label %r", identity.key, entry.values["label"], label)
    entry_model.objects.filter(list_name=IDENTITY_LIST).delete()
    for entry in additions.values():
        entry.list_name = NEW
        entry.values = converted[entry.pk]
        entry.save(update_fields=["list_name", "values"])
    for old in (GLOBAL_LIST, OVERVIEW_LIST, IDENTITY_LIST):
        review_model.objects.filter(list_name=old).update(list_name=NEW)


def backward(apps, schema_editor):
    """Splits `genre_additions` back by `is_overview`; the identities are not recreated."""
    entry_model = apps.get_model("grow", "CurationEntry")
    review_model = apps.get_model("grow", "CurationReviewItem")
    for entry in entry_model.objects.filter(list_name=NEW):
        overview = bool(entry.values.get("is_overview"))
        entry.list_name = OVERVIEW_LIST if overview else GLOBAL_LIST
        entry.values = {"label": entry.values["label"]}
        entry.save(update_fields=["list_name", "values"])
    review_model.objects.filter(list_name=NEW).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0174_entity_lineage_overrides_list"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
