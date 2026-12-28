"""Genre origin places: checked against the places the pipeline accepts (`RegionMapPlace`, imported with the region
map), and reported when a stored origin is not among them."""

from collections.abc import Iterable

from django.db import models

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


def _resolve(identifiers: Iterable[str]) -> dict[str, str]:
    """Current place of each identifier the imported table knows."""
    return dict(RegionMapPlace.objects.filter(identifier__in=list(identifiers)).values_list("identifier", "place_id"))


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
    if RegionMapPlace.objects.filter(identifier=place_id).exists():
        return KNOWN
    if _pending_additions([place_id]):
        return PENDING_ADDITION
    return None


def find_origin_place_errors(entries: models.QuerySet, list_name: str, key: str, exclude_pk) -> dict[str, str]:
    """Why a `genre_origins` row is refused: an unknown place, or another row of the genre naming the same one. Rows
    of other lists pass."""
    if list_name != LIST_NAME:
        return {}
    item_id, place_id = key.split(KEY_SEPARATOR)
    if origin_place_check(place_id) is None:
        return {"place_id": f"Unknown origin place {place_id}. Check the code or add the place first."}
    others = entries.filter(list_name=LIST_NAME, key__startswith=f"{item_id}{KEY_SEPARATOR}").exclude(pk=exclude_pk)
    other_places = [other.split(KEY_SEPARATOR)[1] for other in others.values_list("key", flat=True)]
    resolved = _resolve([place_id, *other_places])
    if place_id in resolved and any(resolved.get(other) == resolved[place_id] for other in other_places):
        return {"place_id": "This genre already has an origin at this place."}
    return {}


def report_origin_places() -> None:
    """Replaces the alerts for stored origins whose place is neither accepted nor being added. No table, no alerts."""
    CurationReviewItem.objects.filter(reason__in=CurationReviewItem.ORIGIN_PLACE_REASONS).delete()
    if not RegionMapPlace.objects.exists():
        return
    keys = list(CurationEntry.objects.filter(list_name=LIST_NAME).order_by("key").values_list("key", flat=True))
    places = {key.split(KEY_SEPARATOR)[1] for key in keys}
    accepted = _resolve(places).keys() | _pending_additions(places)
    CurationReviewItem.objects.bulk_create(
        [
            CurationReviewItem(
                list_name=LIST_NAME,
                key=key,
                column="item_id",
                item_id=item_id,
                reason=CurationReviewItem.Reason.UNKNOWN_ORIGIN_PLACE,
                evidence={"placeId": place_id},
            )
            for key in keys
            for item_id, place_id in [key.split(KEY_SEPARATOR)]
            if place_id not in accepted
        ]
    )
