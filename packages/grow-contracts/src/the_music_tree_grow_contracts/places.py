"""Semantic checks of the accepted origin places, beyond their schema."""

from typing import Any


def places_errors(document: dict[str, Any]) -> list[str]:
    """One error per duplicated identifier and per `placeId` that is not itself listed as an identifier mapping to
    itself. A table passing both has no chain, cycle or missing target."""
    errors: list[str] = []
    places: dict[str, str] = {}
    for row in document["places"]:
        identifier = row["identifier"]
        if identifier in places:
            errors.append(f"places lists identifier {identifier!r} twice")
        places[identifier] = row["placeId"]
    errors.extend(
        f"placeId {target!r} must be listed as an identifier of itself"
        for target in sorted(set(places.values()))
        if places.get(target) != target
    )
    return errors
