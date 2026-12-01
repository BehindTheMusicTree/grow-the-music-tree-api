import pytest

from grow.region_map.bulk_import.merge import _check_years
from tests.integration.region_map.test_region_map import _index, _member, _region

OTTOMAN = _region("Q12560", startYear=1299, endYear=1922, members=None)


def _head(region_id: str, *earlier: dict, **overrides) -> dict:
    members = [*earlier, _member(region_id, 1923)]
    return _region(region_id, startYear=min(m["startYear"] for m in members), members=members, **overrides)


def _check(*regions: dict, **overrides) -> None:
    _check_years(_index(list(regions), **overrides))


def test_lineage_sharing_a_former_state_passes():
    ottoman = _member("Q12560", 1299, 1922)

    _check(OTTOMAN, _head("Q43", ottoman), _head("Q41", ottoman))


def test_dated_admin_unit_and_city_pass():
    _check(
        _region("Q1", kind="admin_unit", startYear=1950, endYear=None),
        _region("Q2", kind="city", startYear=1900, endYear=1990),
        _region("Q3", kind="city"),
    )


@pytest.mark.parametrize(
    ("regions", "message"),
    [
        ([_region("Q1", kind="admin_unit", startYear=2000, endYear=1990)], "is after endYear"),
        ([_region("Q1", kind="city", endYear=1990)], "endYear without a startYear"),
        ([_region(members=[_member("Q1")])], "must end with the region itself"),
        ([_region(members=[_member("Q142"), _member("Q142")])], "lists a member twice"),
        ([_region(members=[_member("Q142", 1950, 1900)], startYear=1950, endYear=1900)], "is after endYear"),
        (
            [_region("Q9", kind="admin_unit"), _region(members=[_member("Q9"), _member("Q142")])],
            "must be a former state",
        ),
        (
            [_region("Q9", kind="zone"), _region(members=[_member("Q9"), _member("Q142")])],
            "must be a former state",
        ),
        (
            [_region("Q7"), _region(members=[_member("Q7"), _member("Q142")])],
            "must be a former state",
        ),
        ([_region(startYear=1800)], "not the earliest member start"),
        ([_region(endYear=2000)], "not the last member's endYear"),
        ([OTTOMAN.copy() | {"endYear": None}], "has no endYear"),
        ([OTTOMAN | {"childIds": ["Q142"]}, _region()], "must have no childIds"),
        ([_region("Q5"), _region(zoneIds=["Q5"])], "not zones"),
        ([OTTOMAN, _region(zoneIds=["Q12560"])], "must not be listed in any zoneIds"),
    ],
)
def test_refuses_inconsistent_dates_and_lineages(regions, message):
    with pytest.raises(ValueError, match=message):
        _check(*regions)


def test_former_state_cannot_sit_in_world_zone_ids():
    with pytest.raises(ValueError, match="must not be listed in any zoneIds"):
        _check(OTTOMAN, worldZoneIds=["Q12560"])


def test_duplicate_region_ids_are_refused():
    with pytest.raises(ValueError, match="same id twice"):
        _check(OTTOMAN | {"endYear": None}, _region("Q12560", kind="zone"))


def test_world_zone_ids_refuse_non_zones():
    with pytest.raises(ValueError, match="world zoneIds name regions that are not zones"):
        _check(_region(), worldZoneIds=["Q142"])
