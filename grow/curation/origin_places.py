"""Genre origin places: checked against the places the pipeline accepts (`RegionMapPlace`, imported with the region
map), and reported when a stored origin is not among them."""

from collections.abc import Iterable

from django.db import models

from grow.curation.place_ids import PlaceResolution, PlaceStatus, find_duplicate_place, place_of, resolve_places
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.region_map.RegionMapPlace import RegionMapPlace

LIST_NAME = "genre_origins"
ADDITIONS_LIST = "entity_additions"
KEY_SEPARATOR = "\t"
KNOWN = "known"
PENDING_ADDITION = "pending_addition"
UNVERIFIED = "unverified"
PLACE_CHECKS = (KNOWN, PENDING_ADDITION, UNVERIFIED)


def _accepted(resolved: dict[str, PlaceResolution]) -> set[str]:
    """The IDs the imported table accepts, themselves or through what they resolve to. A retired ID stays accepted
    while the table lists it as its own place: a candidate city leaves the places document when nothing cites it, and
    citing it again brings it back on the next run."""
    identifiers = set(resolved) | {r.place_id for r in resolved.values() if r.place_id}
    table = dict(RegionMapPlace.objects.filter(identifier__in=identifiers).values_list("identifier", "place_id"))
    return {
        place_id
        for place_id, resolution in resolved.items()
        if (
            table.get(place_id) == place_id
            if resolution.status == PlaceStatus.RETIRED
            else place_id in table or resolution.place_id in table
        )
    }


def _pending_additions(identifiers: Iterable[str]) -> set[str]:
    """Places a curator is adding: they exist once the next pipeline run ingests them, only when they have a kind."""
    keys = CurationEntry.objects.filter(list_name=ADDITIONS_LIST, key__in=list(identifiers)).exclude(
        values__entity_kind=""
    )
    return set(keys.values_list("key", flat=True))


def origin_place_check(place_id: str) -> str | None:
    """How `place_id` was verified, or None when it is refused."""
    if not RegionMapPlace.objects.exists():
        return UNVERIFIED
    resolved = resolve_places([place_id])
    if place_id in _accepted(resolved):
        return KNOWN
    if _pending_additions([place_id, resolved[place_id].effective(place_id)]):
        return PENDING_ADDITION
    return None


def find_origin_place_errors(entries: models.QuerySet, list_name: str, key: str, exclude_pk) -> dict[str, str]:
    """Why a `genre_origins` row is refused: an unknown place, or another row of the genre naming the same one. Rows
    of other lists pass."""
    if list_name != LIST_NAME:
        return {}
    place_id = place_of(key)
    if origin_place_check(place_id) is None:
        return {"place_id": f"Unknown origin place {place_id}. Check the code or add the place first."}
    # A row whose key stays the same keeps being editable, even once a redirect made it a duplicate.
    if exclude_pk is not None and entries.filter(pk=exclude_pk, key=key).exists():
        return {}
    item_id = key.split(KEY_SEPARATOR, maxsplit=1)[0]
    others = entries.filter(list_name=LIST_NAME, key__startswith=f"{item_id}{KEY_SEPARATOR}").exclude(pk=exclude_pk)
    if find_duplicate_place(others.values_list("key", flat=True), place_id):
        return {"place_id": "This genre already has an origin at this place."}
    return {}


def report_origin_places() -> None:
    """Replaces the alerts for stored origins whose place is neither accepted nor being added. No table, no alerts."""
    CurationReviewItem.objects.filter(reason__in=CurationReviewItem.ORIGIN_PLACE_REASONS).delete()
    if not RegionMapPlace.objects.exists():
        return
    keys = list(CurationEntry.objects.filter(list_name=LIST_NAME).order_by("key").values_list("key", flat=True))
    resolved = resolve_places(map(place_of, keys))
    pending = _pending_additions(set(resolved) | {r.effective(p) for p, r in resolved.items()})
    accepted = _accepted(resolved) | {p for p, r in resolved.items() if {p, r.effective(p)} & pending}
    CurationReviewItem.objects.bulk_create(
        [
            CurationReviewItem(
                list_name=LIST_NAME,
                key=key,
                column="item_id",
                item_id=item_id,
                reason=CurationReviewItem.Reason.UNKNOWN_ORIGIN_PLACE,
                evidence={
                    "placeId": place_id,
                    "placeStatus": PlaceStatus.RETIRED
                    if resolved[place_id].status == PlaceStatus.RETIRED
                    else PlaceStatus.UNKNOWN,
                },
            )
            for key in keys
            for item_id, place_id in [key.split(KEY_SEPARATOR)]
            if place_id not in accepted
        ]
    )
