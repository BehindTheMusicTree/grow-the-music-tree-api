"""The cultural identity registry (periods, places and languages): checked as a whole on writes and export.
Its places and adopted overviews are checked against what Grow knows when a row is written."""

from typing import TYPE_CHECKING, Any

from django.db import models
from the_music_tree_grow_contracts.curation_lists import (
    IDENTITY_LANGUAGES_LIST,
    IDENTITY_PERIODS_LIST,
    IDENTITY_PLACES_LIST,
    validate_identity_languages,
    validate_identity_registry,
)

if TYPE_CHECKING:
    from grow.curation.rows import ParsedRow

LISTS = (IDENTITY_PERIODS_LIST, IDENTITY_PLACES_LIST, IDENTITY_LANGUAGES_LIST)
KEY_SEPARATOR = "\t"


def _period(key: str, values: dict[str, Any]) -> dict[str, Any]:
    return {"period_id": key, **values}


def _place(key: str) -> tuple[str, str]:
    period_id, place_id = key.split(KEY_SEPARATOR)
    return period_id, place_id


def find_identity_registry_violation(
    entries: models.QuerySet, list_name: str | None = None, parsed: ParsedRow | None = None, exclude_pk: Any = None
) -> str | None:
    """Why the stored registry, minus the entry at `exclude_pk` and plus `parsed` of `list_name`, is invalid."""
    rows = entries.filter(list_name__in=LISTS).exclude(pk=exclude_pk).values_list("list_name", "key", "values")
    periods = []
    places = []
    languages = []
    try:
        for name, key, values in [*rows, *([(list_name, parsed.key, parsed.values)] if parsed else [])]:
            if name == IDENTITY_PERIODS_LIST:
                periods.append(_period(key, values))
            elif name == IDENTITY_PLACES_LIST:
                places.append(_place(key))
            elif name == IDENTITY_LANGUAGES_LIST:
                period_id, code = key.split(KEY_SEPARATOR)
                languages.append((period_id, code))
        validate_identity_registry(periods, places)
        validate_identity_languages((period["period_id"] for period in periods), languages)
    except ValueError as e:
        return str(e)
    return None


def find_identity_registry_write_error(
    entries: models.QuerySet, list_name: str, parsed: ParsedRow | None, exclude_pk: Any
) -> str | None:
    """Why writing `parsed` over the entry at `exclude_pk` (or removing it, without `parsed`) would break the
    registry. Writes of other lists pass."""
    if list_name not in LISTS:
        return None
    return find_identity_registry_violation(entries, list_name, parsed, exclude_pk)


def _place_error(period: dict[str, Any], place_id: str) -> str | None:
    from grow.curation.place_graph import load_place_graph
    from grow.curation.place_ids import resolve_places, unresolved_error

    loaded = load_place_graph()
    if loaded is None:
        return "No region map imported yet"
    resolution = resolve_places([place_id])[place_id]
    current = resolution.effective(place_id)
    if current not in loaded.graph:
        return unresolved_error(place_id, resolution)
    span = loaded.spans[current]
    starts = [year for year in (span.start, int(period["start_year"]) if period["start_year"] else None) if year]
    ends = [year for year in (span.end, int(period["end_year"]) if period["end_year"] else None) if year]
    if starts and ends and max(starts) >= min(ends):
        return f"{place_id} does not exist during {period['period_id']}"
    return None


def find_identity_reference_errors(
    entries: models.QuerySet, list_name: str, parsed: ParsedRow, exclude_pk: Any
) -> dict[str, str]:
    """Why a row names a place the region map lacks during its period, or adopts something that is not a known
    overview. Call after the registry check, which guarantees that an association's period exists."""
    if list_name == IDENTITY_PLACES_LIST:
        period_id, place_id = _place(parsed.key)
        values = entries.values_list("values", flat=True).get(list_name=IDENTITY_PERIODS_LIST, key=period_id)
        error = _place_error(_period(period_id, values), place_id)
        return {"place_id": error} if error else {}
    if list_name != IDENTITY_PERIODS_LIST:
        return {}
    from grow.curation.rule_set import known_kinds

    overview = parsed.values["overview_item_id"]
    if overview and known_kinds(entries, [overview]).get(overview) != "overview":
        return {"overview_item_id": f"{overview} is not a known overview"}
    # Only a change of years can move an associated place out of its period.
    stored = entries.filter(pk=exclude_pk).values_list("values", flat=True).first()
    if stored is None or all(stored[c] == parsed.values[c] for c in ("start_year", "end_year")):
        return {}
    keys = entries.filter(list_name=IDENTITY_PLACES_LIST, key__startswith=f"{parsed.key}{KEY_SEPARATOR}")
    for key in keys.order_by("key").values_list("key", flat=True):
        error = _place_error(_period(parsed.key, parsed.values), _place(key)[1])
        if error:
            return {"start_year": error}
    return {}
