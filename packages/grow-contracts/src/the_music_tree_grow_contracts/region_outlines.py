"""The outlines the pipeline delivers for a region edition, and what tells grow that one of them is out of date."""

from collections.abc import Collection, Mapping
from typing import Any

from .place_reference import _drawing_references
from .reference_edition import canonical_bytes, digest

OUTLINE_STATES = ("ready", "pending", "stale")
# Recipe fields that document the drawing without changing it.
_UNDRAWN_RECIPE_FIELDS = frozenset({"definition", "issue", "complete"})


def drawing_fingerprints(places: Mapping[str, Mapping], retired: Collection[str] = ()) -> dict[str, str]:
    """The digest of everything that draws each active place, the places its outline is built from included.

    The period outlines of a place count for that place only: the outlines built from it use its current one.
    `places` and `retired` must have passed `place_problems`: every drawing reference of an active place exists
    and they form no cycle.
    """
    outlines: dict[str, str] = {}
    visiting: set[str] = set()

    def current_outline(place_id: str) -> str:
        if place_id in outlines:
            return outlines[place_id]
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
            # The pipeline ignores the Natural Earth polygons of a place that has ended.
            "naturalEarth": place["identifiers"]["naturalEarth"] if place["endYear"] is None else [],
            "parts": {target: current_outline(target) for _, target in _drawing_references(place)},
        }
        visiting.discard(place_id)
        outlines[place_id] = digest(canonical_bytes(drawing))
        return outlines[place_id]

    def periods(place: Mapping) -> list[dict]:
        return [
            {key: value for key, value in period.items() if key != "definition"} for period in place["periodOutlines"]
        ]

    return {
        place_id: digest(canonical_bytes({"current": current_outline(place_id), "periods": periods(place)}))
        for place_id, place in places.items()
        if place_id not in retired
    }


def region_outlines_errors(document: Any) -> list[str]:
    """One error per violation of the `region_outlines` document."""
    # Imported here: the package imports this module while it loads.
    from . import first_error  # noqa: PLC0415

    error = first_error("region_outlines", document)
    return [] if error is None else [error]
