"""The outlines the pipeline delivers for a region edition, and what tells grow that one of them is out of date."""

from collections.abc import Mapping
from typing import Any

from .place_reference import _drawing_references
from .reference_edition import canonical_bytes, digest

OUTLINE_STATES = ("ready", "pending", "stale")
# Recipe fields that document the drawing without changing it.
_UNDRAWN_RECIPE_FIELDS = frozenset({"definition", "issue", "complete"})


def drawing_fingerprints(places: Mapping[str, Mapping]) -> dict[str, str]:
    """The digest of everything that draws each place, the places its outline is built from included.

    `places` must have passed `place_problems`: every drawing reference exists and they form no cycle.
    """
    found: dict[str, str] = {}
    visiting: set[str] = set()

    def fingerprint(place_id: str) -> str:
        if place_id in found:
            return found[place_id]
        if place_id in visiting:
            raise ValueError(f"{place_id}: its outline is built from itself")
        visiting.add(place_id)
        place = places[place_id]
        recipe, partition = place["recipe"], place["partition"]
        drawing = {
            "partition": None if partition is None else partition["members"],
            "recipe": None
            if recipe is None
            else {key: value for key, value in recipe.items() if key not in _UNDRAWN_RECIPE_FIELDS},
            "ownOutline": place["ownOutline"] is not None,
            "naturalEarth": place["identifiers"]["naturalEarth"],
            "ended": place["endYear"] is not None,
            "parts": {target: fingerprint(target) for _, target in _drawing_references(place)},
        }
        visiting.discard(place_id)
        found[place_id] = digest(canonical_bytes(drawing))
        return found[place_id]

    for place_id in places:
        fingerprint(place_id)
    return found


def region_outlines_errors(document: Any) -> list[str]:
    """One error per violation of the `region_outlines` document."""
    # Imported here: the package imports this module while it loads.
    from . import first_error  # noqa: PLC0415

    error = first_error("region_outlines", document)
    return [] if error is None else [error]
