"""Seed the region editions from a pipeline `place_reference` document, publishing only its differences.

The `ReferenceState` row is locked before the changeset, the reverse of the `grow.reference.service` order: a
publication between reading the current places and publishing would leave the places this document does not change
stale, which the conflict check does not see. It cannot deadlock, since the changeset is created by this transaction
and the `places` domain does not take the catalogue gate.
"""

from dataclasses import dataclass

from django.db import transaction
from the_music_tree_grow_contracts import place_reference_errors

from grow.reference import content, domains, places, service
from grow.reference.domains import PLACE, EditionKind
from grow.reference.errors import ReferenceInvalid
from grow.reference.models import Changeset, ReferenceState


class SeedRefused(Exception):
    """The document itself cannot be seeded."""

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


def seed_places(document: dict, *, dry_run: bool) -> SeedReport:
    """Publish the differences between `document` and the current places, or raise without writing anything."""
    if errors := place_reference_errors(document):
        raise SeedRefused(errors)
    licensed = domains.LICENSES[EditionKind.REGION]
    # The edition stores the licensed credits, not the document's ones.
    if unknown := [credit for credit in document["credits"] if credit not in licensed]:
        raise SeedRefused([f"unknown credit: {credit['credit']}" for credit in unknown])
    with transaction.atomic():
        state = ReferenceState.objects.select_for_update().get(pk=1)
        current = service.load_content(state.current_region).get(PLACE, {}) if state.current_region else {}
        changes, counts = _differences(current, document["places"])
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
    return SeedReport(**counts, edition=edition)


def _differences(current: dict, seeded: dict) -> tuple[dict, dict[str, int]]:
    """The changes turning the `current` stored places into the `seeded` ones, and their counts."""
    changes = {}
    counts = {"created": 0, "updated": 0, "retired": 0, "unchanged": 0}
    for place_id, value in seeded.items():
        stored = current.get(place_id)
        value = {**value, "status": places.ACTIVE}
        if stored is not None and content.canonical_bytes(stored) == content.canonical_bytes(value):
            counts["unchanged"] += 1
            continue
        counts["created" if stored is None else "updated"] += 1
        changes[PLACE, place_id] = value
    for place_id in current.keys() - seeded.keys():
        stored = current[place_id]
        if stored["status"] == places.RETIRED:
            counts["unchanged"] += 1
            continue
        counts["retired"] += 1
        changes[PLACE, place_id] = {**stored, "status": places.RETIRED, "replacedBy": None}
    return changes, counts
