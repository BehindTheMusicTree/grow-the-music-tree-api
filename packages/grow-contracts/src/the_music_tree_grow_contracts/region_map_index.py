from typing import Any

from .region_map_sources import region_map_sources_errors

LISTED_MAX = 20


def region_map_index_errors(index: dict[str, Any]) -> list[str]:
    """Collect semantic errors from a schema-valid region map index in validation order."""
    errors: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}
    for region in index["regions"]:
        by_id.setdefault(region["id"], region)
        overview = region["overviewItemId"]
        if overview is not None and not any(
            genre["itemId"] == overview and genre["relation"] != "tradition" for genre in region["genres"]
        ):
            errors.append(f"region {region['id']} overviewItemId {overview!r} must be one of its non-tradition genres")
    _check_level_ids(index, set(by_id), errors)
    _check_genre_homes(index, set(by_id), errors)
    if len(by_id) != len(index["regions"]):
        errors.append("regions list the same id twice")
    _check_years(index, by_id, errors)
    _check_periods(index, by_id, errors)
    errors.extend(region_map_sources_errors(index.get("sources")))
    return errors


def _listed(values: set[str]) -> str:
    return ", ".join(sorted(values)[:LISTED_MAX]) + (" …" if len(values) > LISTED_MAX else "")


def _check_level_ids(index: dict[str, Any], region_ids: set[str], errors: list[str]) -> None:
    """Every level a region (or the world) opens onto must name regions that exist, so a click never drills nowhere."""
    for owner, key, ids in [
        *((r["id"], key, r[key]) for r in index["regions"] for key in ("childIds", "zoneIds", "cityIds") if key in r),
        *(("world", key, index[key]) for key in ("worldChildIds", "worldZoneIds")),
    ]:
        if missing := set(ids) - region_ids:
            errors.append(f"{owner} {key} name unknown regions: {_listed(missing)}")


def _check_genre_homes(index: dict[str, Any], region_ids: set[str], errors: list[str]) -> None:
    """Selecting a genre selects its homes, so each must be a drawn region."""
    for item_id, homes in index["genreHomes"].items():
        if missing := set(homes) - region_ids:
            errors.append(f"genre {item_id} genreHomes name unknown regions: {_listed(missing)}")


def _check_years(index: dict[str, Any], by_id: dict[str, dict[str, Any]], errors: list[str]) -> None:
    """Dates and lineages: what the schema cannot say. A head (country with `members`) owns its lineage, a former state
    (country without) is only ever a member, and zones are the only regions a `zoneIds` may name."""
    zones = set(index["worldZoneIds"])
    for region in index["regions"]:
        zones.update(region["zoneIds"])
    for region in index["regions"]:
        _check_span(f"region {region['id']}", region.get("startYear"), region.get("endYear"), errors)
        members = region.get("members")
        if region["kind"] == "country" and members is not None:
            _check_head(region, members, by_id, errors)
        elif region["kind"] == "country":
            _check_former_state(region, zones, errors)
    for owner, ids in [
        *((f"region {r['id']}", r["zoneIds"]) for r in index["regions"]),
        ("world", index["worldZoneIds"]),
    ]:
        if not_zones := {i for i in ids if i in by_id and by_id[i]["kind"] != "zone"}:
            errors.append(f"{owner} zoneIds name regions that are not zones: {_listed(not_zones)}")


def _check_periods(index: dict[str, Any], by_id: dict[str, dict[str, Any]], errors: list[str]) -> None:
    """A zone's `periodIds` are former states (countries without `members`), each under a single zone."""
    owners: dict[str, list[str]] = {}
    for zone in index["regions"]:
        period_ids = zone.get("periodIds", [])
        if unknown := {i for i in period_ids if i not in by_id}:
            errors.append(f"zone {zone['id']} periodIds name unknown regions: {_listed(unknown)}")
        if not_former := {i for i in period_ids if i in by_id and not _is_former_state(by_id[i])}:
            errors.append(f"zone {zone['id']} periodIds name regions that are not former states: {_listed(not_former)}")
        for period_id in set(period_ids):
            owners.setdefault(period_id, []).append(zone["id"])
    for period_id, zone_ids in owners.items():
        if len(zone_ids) > 1:
            errors.append(f"period {period_id} is listed under several zones")


def _is_former_state(region: dict[str, Any]) -> bool:
    return region["kind"] == "country" and "members" not in region


def _check_span(label: str, start: int | None, end: int | None, errors: list[str]) -> None:
    if end is not None and start is None:
        errors.append(f"{label} has an endYear without a startYear")
    if start is not None and end is not None and start > end:
        errors.append(f"{label} startYear {start} is after endYear {end}")


def _check_head(
    region: dict[str, Any], members: list[dict[str, Any]], by_id: dict[str, dict[str, Any]], errors: list[str]
) -> None:
    label = f"region {region['id']} lineage"
    ids = [member["id"] for member in members]
    if len(set(ids)) != len(ids):
        errors.append(f"{label} lists a member twice")
    if ids[-1] != region["id"]:
        errors.append(f"{label} must end with the region itself, got {ids[-1]!r}")
    for member in members:
        _check_span(f"{label} member {member['id']}", member["startYear"], member["endYear"], errors)
    for member_id in ids[:-1]:
        member = by_id.get(member_id)
        if member is not None and (member["kind"] != "country" or "members" in member):
            errors.append(f"{label} member {member_id} must be a former state: a country without members")
    starts = [member["startYear"] for member in members if member["startYear"] is not None]
    if region["startYear"] != (min(starts) if starts else None):
        errors.append(f"{label} startYear {region['startYear']} is not the earliest member start")
    if region["endYear"] != members[-1]["endYear"]:
        errors.append(f"{label} endYear {region['endYear']} is not the last member's endYear")


def _check_former_state(region: dict[str, Any], zones: set[str], errors: list[str]) -> None:
    label = f"former state {region['id']}"
    if region["endYear"] is None:
        errors.append(f"{label} has no endYear")
    if region["childIds"]:
        errors.append(f"{label} must have no childIds")
    if region["id"] in zones:
        errors.append(f"{label} must not be listed in any zoneIds")
