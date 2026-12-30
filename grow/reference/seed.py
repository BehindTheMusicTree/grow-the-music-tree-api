"""Seed the region editions from a pipeline `place_reference` document, publishing only its differences.

The `ReferenceState` row is locked before the changeset, the reverse of the `grow.reference.service` order: a
publication between reading the current places and publishing would leave the places this document does not change
stale, which the conflict check does not see. It cannot deadlock, since the changeset is created by this transaction
and the `places` domain does not take the catalogue gate.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Set as AbstractSet
from dataclasses import dataclass

from django.db import transaction
from django.db.models import F
from the_music_tree_grow_contracts import place_reference_errors

from grow.model.region_map.RegionMapPlace import RegionMapPlace
from grow.reference import content, domains, place_tmt_ids, places, service
from grow.reference.domains import PLACE, EditionKind
from grow.reference.errors import ReferenceInvalid
from grow.reference.models import Changeset, ReferenceState


class SeedRefused(Exception):
    """The document or operator decisions cannot be seeded."""

    def __init__(self, errors: list[str]):
        super().__init__(errors)
        self.errors = errors


@dataclass(frozen=True)
class SeedReport:
    created: int
    updated: int
    retired: int
    unchanged: int
    # `None` when nothing was published: no difference, or a dry run.
    edition: int | None
    redirected: int = 0
    notices: tuple[str, ...] = ()


def seed_places(
    document: dict,
    *,
    dry_run: bool,
    decisions: object = None,
    restore: AbstractSet[str] = frozenset(),
    retire_missing: str | None = None,
) -> SeedReport:
    """Publish the differences between `document` and the current places, or raise without writing anything."""
    if errors := place_reference_errors(document):
        raise SeedRefused(errors)
    licensed = domains.LICENSES[EditionKind.REGION]
    # The edition stores the licensed credits, not the document's ones.
    if unknown := [credit for credit in document["credits"] if credit not in licensed]:
        raise SeedRefused([f"unknown credit: {credit['credit']}" for credit in unknown])
    explicit = _decisions(decisions)
    if retire_missing is not None and not retire_missing.strip():
        raise SeedRefused(["--retire-missing requires a non-blank reason"])
    with transaction.atomic():
        state = ReferenceState.objects.select_for_update().get(pk=1)
        current = service.load_content(state.current_region).get(PLACE, {}) if state.current_region else {}
        aliases = dict(RegionMapPlace.objects.exclude(identifier=F("place_id")).values_list("identifier", "place_id"))
        upgraded = {place_id: _with_wikidata(place_id, value) for place_id, value in current.items()}
        changes, counts, notices = _differences(
            upgraded,
            document["places"],
            aliases=aliases,
            explicit=explicit,
            restore=restore,
            retire_missing=retire_missing,
        )
        # The places the document no longer holds, retired ones included, must still follow the current shape.
        for place_id, value in upgraded.items():
            if value is not current[place_id] and (PLACE, place_id) not in changes:
                changes[PLACE, place_id] = value
                counts["updated"] += 1
                counts["unchanged"] -= 1
        edition = None
        if changes:
            changeset = service.create_changeset(
                author=None,
                reason=f"Seed from pipeline run {document['runId']}",
                changes=changes,
                origin=Changeset.Origin.IMPORT,
                base=service.Base(region=state.current_region_id, genre=state.current_genre_id),
            )
            if dry_run:
                if problems := service.preview(changeset).problems:
                    raise ReferenceInvalid(problems)
                transaction.set_rollback(True)
            else:
                edition = service.publish(changeset, actor=None).region
        elif not dry_run:
            # The projection can lag the current edition: just migrated, or after a rollback and roll-forward.
            places.project_redirects(current)
    return SeedReport(**counts, edition=edition, notices=tuple(sorted(notices)))


def _with_wikidata(place_id: str, value: dict) -> dict:
    """`value`, itself unless its facts predate `identifiers.wikidata`: the key then names the item, if it has one."""
    identifiers = value.get("identifiers")
    if identifiers is None or "wikidata" in identifiers:
        return value
    item = place_id.partition("@")[0]
    wikidata = [item] if re.fullmatch(r"Q[1-9][0-9]*", item) else []
    return {**value, "identifiers": {**identifiers, "wikidata": wikidata}}


OPERATIONS = ("rename", "merge")


def _decisions(raw: object) -> dict[str, tuple[str | None, str, str | None]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise SeedRefused(["decisions must be an object keyed by place ID"])
    decisions = {}
    errors = []
    for place_id, value in raw.items():
        if (
            not isinstance(place_id, str)
            or not isinstance(value, dict)
            or value.keys() - {"operation"} != {"replacedBy", "reason"}
            or not isinstance(value["replacedBy"], str | None)
            or not isinstance(value["reason"], str)
            or not value["reason"].strip()
        ):
            errors.append(f"{place_id}: expected replacedBy (place ID or null) and a non-blank reason")
        elif value["replacedBy"] is None and "operation" in value:
            errors.append(f"{place_id}: operation is only for a replaced place")
        elif value["replacedBy"] is not None and value.get("operation") not in OPERATIONS:
            errors.append(f"{place_id}: expected operation, one of {', '.join(OPERATIONS)}")
        else:
            decisions[place_id] = (value["replacedBy"], value["reason"], value.get("operation"))
    if errors:
        raise SeedRefused(sorted(errors))
    return decisions


def _differences(
    current: dict,
    seeded: dict,
    *,
    aliases: dict[str, str],
    explicit: dict[str, tuple[str | None, str, str | None]],
    restore: AbstractSet[str],
    retire_missing: str | None,
) -> tuple[dict, dict[str, int], list[str]]:
    changes = {}
    counts = {"created": 0, "updated": 0, "retired": 0, "redirected": 0, "unchanged": 0}
    errors = [f"{place_id}: restore_not_in_document" for place_id in restore - seeded.keys()]
    notices = []
    periods: dict[str, list[str]] = defaultdict(list)
    for place_id in seeded:
        item, separator, _year = place_id.partition("@")
        if separator and item.startswith("Q"):
            periods[item].append(place_id)

    for place_id, facts in seeded.items():
        stored = current.get(place_id)
        if place_id in explicit or (stored and stored.get("replacedBy") is not None and place_id not in restore):
            errors.append(f"{place_id}: redirect_is_published_place")
            continue
        value = {**facts, "status": places.ACTIVE}
        if stored is not None and "tmtId" in stored:
            value["tmtId"] = stored["tmtId"]
        if (
            stored is not None
            and "tmtId" in value
            and content.canonical_bytes(stored) == content.canonical_bytes(value)
        ):
            counts["unchanged"] += 1
        else:
            counts["created" if stored is None else "updated"] += 1
            changes[place_id] = value

    # Replaced IDs: source -> (target, reason, operation); the operation of an alias is decided below.
    replaced: dict[str, tuple[str | None, str, str | None]] = {}
    for place_id in (current.keys() | explicit.keys() | aliases.keys()) - seeded.keys():
        stored = current.get(place_id, {})
        alias = aliases.get(place_id)
        decision = explicit.get(place_id)
        if decision is None:
            if stored.get("status") == places.RETIRED:
                if alias is not None and alias in seeded and alias != stored.get("replacedBy"):
                    notices.append(f"{place_id}: keeping stored retirement instead of region map alias to {alias}")
                counts["unchanged"] += 1
                continue
            if candidates := periods.get(place_id):
                if stored:
                    choices = ", ".join(sorted(candidates))
                    errors.append(f"{place_id}: missing_place, choose a period or retire it: {choices}")
                elif alias in seeded:
                    notices.append(f"{place_id}: ignoring region map alias for a place split into periods")
                continue
            if alias is not None and alias in seeded:
                decision = (alias, "accepted identifier in the region map", None)
            elif not stored:
                continue
            elif retire_missing is not None:
                decision = (None, retire_missing, None)
            else:
                errors.append(f"{place_id}: missing_place, redirect or retire it")
                continue
        replaced[place_id] = decision

    renames = _renames(current, seeded, replaced, errors)
    for place_id, (target, reason, _operation) in replaced.items():
        stored = current.get(place_id, {})
        value = {**stored, **places.retirement(target, reason)}
        if place_id in renames:
            del value["tmtId"]
        if value == stored:
            counts["unchanged"] += 1
        else:
            changes[place_id] = value
            counts["redirected" if target is not None else "retired"] += 1
    if errors:
        raise SeedRefused(sorted(errors))
    place_tmt_ids.assign(current, changes, renames)
    return {(PLACE, place_id): value for place_id, value in changes.items()}, counts, notices


def _renames(
    current: dict, seeded: dict, replaced: dict[str, tuple[str | None, str, str | None]], errors: list[str]
) -> dict[str, str]:
    """The sources whose `tmtId` moves to their target, the rules of each operation checked into `errors`."""
    # The sources handing a region over to each target: a place never published holds no ID.
    sources = Counter(target for source, (target, _, _) in replaced.items() if "tmtId" in current.get(source, {}))
    renames = {}
    for source, (target, _reason, operation) in replaced.items():
        stored = current.get(source, {})
        if target is None or operation == "merge":
            continue
        if operation is None:
            # An alias renames only a place that is new and replaces a single one.
            if "tmtId" in stored and target not in current and sources[target] == 1:
                renames[source] = target
            continue
        if "tmtId" not in stored:
            # Replaying an applied rename changes nothing.
            if not (stored.get("status") == places.RETIRED and stored.get("replacedBy") == target):
                errors.append(f"{source}: rename_without_tmt_id")
        elif target not in seeded:
            errors.append(f"{source}: rename_target_not_in_document")
        elif "tmtId" in current.get(target, {}):
            errors.append(f"{source}: rename_target_has_tmt_id")
        else:
            renames[source] = target
    shared = {target for target, count in Counter(renames.values()).items() if count > 1}
    errors.extend(f"{source}: rename_target_shared" for source, target in renames.items() if target in shared)
    return renames
