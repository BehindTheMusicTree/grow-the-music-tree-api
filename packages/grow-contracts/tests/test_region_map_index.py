from copy import deepcopy

import pytest
from the_music_tree_grow_contracts import first_error, region_map_index_errors


def _member(member_id: str, start: int | None = 1900, end: int | None = None) -> dict:
    return {"id": member_id, "name": member_id, "startYear": start, "endYear": end}


def _region(region_id: str = "Q142", **overrides) -> dict:
    """A country is a head with its own one-member lineage unless `overrides` change it; pass `members=None` to drop it."""
    kind = overrides.get("kind", "country")
    dates = {"startYear": 1900, "endYear": None, "members": [_member(region_id)]} if kind == "country" else {}
    region = {
        "id": region_id,
        "name": region_id,
        "kind": "country",
        "parentId": None,
        "childIds": [],
        "zoneIds": [],
        "bbox": [0, 0, 1, 1],
        "centroid": [0.5, 0.5],
        "overviewItemId": None,
        "inheritedOverviewItemId": None,
        "genres": [],
        "songCount": 1,
        "genreCount": 1,
        **dates,
        **overrides,
    }
    return {key: value for key, value in region.items() if key != "members" or value is not None}


def _index(regions: list[dict] | None = None, **overrides) -> dict:
    return {
        "regions": [_region()] if regions is None else regions,
        "tileset": "0" * 64,
        "worldChildIds": [],
        "worldZoneIds": [],
        "genreHomes": {},
        "sources": _sources([OSM_CREDIT, NATURAL_EARTH_CREDIT]),
        **overrides,
    }


OTTOMAN = _region("Q12560", startYear=1299, endYear=1922, members=None)


def _head(region_id: str, *earlier: dict, **overrides) -> dict:
    members = [*earlier, _member(region_id, 1923)]
    return _region(region_id, startYear=min(m["startYear"] for m in members), members=members, **overrides)


def _errors(*regions: dict, **overrides) -> list[str]:
    index = _index(list(regions), **overrides)
    assert first_error("region_map", index) is None
    return region_map_index_errors(index)


def test_lineage_sharing_a_former_state_passes():
    ottoman = _member("Q12560", 1299, 1922)

    assert _errors(OTTOMAN, _head("Q43", ottoman), _head("Q41", ottoman)) == []


def test_dated_admin_unit_and_city_pass():
    assert (
        _errors(
            _region("Q1", kind="admin_unit", startYear=1950, endYear=None),
            _region("Q2", kind="city", startYear=1900, endYear=1990),
            _region("Q3", kind="city"),
        )
        == []
    )


@pytest.mark.parametrize(
    ("regions", "message"),
    [
        ([_region("Q1", kind="admin_unit", startYear=2000, endYear=1990)], "is after endYear"),
        ([_region("Q1", kind="city", endYear=1990)], "endYear without a startYear"),
        ([_region(members=[_member("Q1")])], "must end with the region itself"),
        ([_region(members=[_member("Q142"), _member("Q142")])], "lists a member twice"),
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
    assert any(message in error for error in _errors(*regions))


def test_former_state_cannot_sit_in_world_zone_ids():
    assert _errors(OTTOMAN, worldZoneIds=["Q12560"]) == [
        "former state Q12560 must not be listed in any zoneIds",
        "world zoneIds name regions that are not zones: Q12560",
    ]


def test_duplicate_ids_do_not_hide_an_invalid_first_region():
    assert _errors(OTTOMAN | {"endYear": None}, _region("Q12560", kind="zone")) == [
        "regions list the same id twice",
        "former state Q12560 has no endYear",
    ]


def test_reports_unknown_targets_in_field_order():
    assert _errors(
        _region(childIds=["Q8", "Q7", "Q8"], zoneIds=["Q6"], cityIds=["Q5"]),
        worldChildIds=["Q4"],
        worldZoneIds=["Q3"],
    ) == [
        "Q142 childIds name unknown regions: Q7, Q8",
        "Q142 zoneIds name unknown regions: Q6",
        "Q142 cityIds name unknown regions: Q5",
        "world worldChildIds name unknown regions: Q4",
        "world worldZoneIds name unknown regions: Q3",
    ]


@pytest.mark.parametrize("relation", [None, "tradition", "global"])
def test_overview_must_reference_a_non_tradition_genre(relation):
    genres = [] if relation is None else [{"itemId": "Q2", "relation": relation}]
    expected = (
        [] if relation == "global" else ["region Q142 overviewItemId 'Q2' must be one of its non-tradition genres"]
    )
    assert _errors(_region(overviewItemId="Q2", genres=genres)) == expected


def test_valid_zones_and_undrawn_predecessor():
    assert (
        _errors(
            _region(zoneIds=["Q2"], startYear=1800, members=[_member("Q3", 1800, 1900), _member("Q142")]),
            _region("Q2", kind="zone"),
            worldZoneIds=["Q2"],
        )
        == []
    )


def test_lineage_member_requires_start_when_end_is_present():
    head = _region(members=[_member("Q2", None, 1899), _member("Q142")])
    assert _errors(head) == ["region Q142 lineage member Q2 has an endYear without a startYear"]


INVERTED_SPAN = "region Q1009 lineage member Q60023785 startYear 1972 is after endYear 1960"


def test_rejects_incident_member_span():
    head = _head("Q1009", _member("Q60023785", 1972, 1960))
    assert _errors(head) == [INVERTED_SPAN]


def test_collects_independent_errors_without_mutating_the_index():
    head = _head("Q1009", _member("Q60023785", 1972, 1960), endYear=2000)
    index = _index([head], worldZoneIds=["Q3"])
    expected = [
        "world worldZoneIds name unknown regions: Q3",
        INVERTED_SPAN,
        "region Q1009 lineage endYear 2000 is not the last member's endYear",
    ]
    original = deepcopy(index)

    assert first_error("region_map", index) is None
    assert region_map_index_errors(index) == expected
    assert region_map_index_errors(index) == expected
    assert index == original


def test_zone_lists_former_states_as_periods():
    assert _errors(_region("Q2", kind="zone", periodIds=["Q12560"]), OTTOMAN) == []


@pytest.mark.parametrize(
    ("regions", "message"),
    [
        ([_region("Q2", kind="zone", periodIds=["Q9"])], "zone Q2 periodIds name unknown regions: Q9"),
        (
            [_region("Q2", kind="zone", periodIds=["Q142"]), _region()],
            "zone Q2 periodIds name regions that are not former states: Q142",
        ),
        (
            [
                _region("Q2", kind="zone", periodIds=["Q12560"]),
                _region("Q3", kind="zone", periodIds=["Q12560"]),
                OTTOMAN,
            ],
            "period Q12560 is listed under several zones",
        ),
    ],
)
def test_refuses_invalid_zone_periods(regions, message):
    assert _errors(*regions) == [message]


def test_genre_homes_name_drawn_regions():
    assert _errors(_region(), _region("Q30"), genreHomes={"Q11399": ["Q30", "Q142"]}) == []
    assert _errors(_region(), genreHomes={"Q11399": ["Q145", "Q142"]}) == [
        "genre Q11399 genreHomes name unknown regions: Q145"
    ]


@pytest.mark.parametrize("homes", [{"Q11399": []}, {"Q11399": ["Q142", "Q142"]}, {"": ["Q142"]}])
def test_schema_refuses_empty_duplicate_or_unnamed_genre_homes(homes):
    assert first_error("region_map", _index(genreHomes=homes)) is not None


def test_schema_requires_genre_homes():
    index = _index()
    del index["genreHomes"]
    assert first_error("region_map", index) is not None


OSM_CREDIT = {
    "credit": "© OpenStreetMap contributors",
    "license": "ODbL-1.0",
    "licenseUrl": "https://www.openstreetmap.org/copyright",
    "sourceUrl": None,
    "citation": None,
}
NATURAL_EARTH_CREDIT = {
    "credit": "Made with Natural Earth. Free vector and raster map data @ naturalearthdata.com.",
    "license": "public-domain",
    "licenseUrl": "https://www.naturalearthdata.com/about/terms-of-use/",
    "sourceUrl": "https://www.naturalearthdata.com/",
    "citation": None,
}
ODBL_LICENSE = {"name": "ODbL-1.0", "url": "https://opendatacommons.org/licenses/odbl/1-0/"}


def _sources(credits: list[dict], database_license: dict | None = ODBL_LICENSE) -> dict:
    return {
        "geography": {
            "notice": "Region geography contains information from © OpenStreetMap contributors.",
            "databaseLicense": database_license,
            "dataOffer": None,
            "credits": credits,
        }
    }


def test_sources_are_required():
    index = _index()
    del index["sources"]
    assert first_error("region_map", index) is not None


def test_valid_sources_pass():
    sources = _sources([OSM_CREDIT, NATURAL_EARTH_CREDIT])
    sources["geography"]["dataOffer"] = {"url": "https://example.org/offer", "version": "1"}
    assert _errors(_region(), sources=sources) == []


def test_duplicate_source_credit_is_refused():
    assert _errors(_region(), sources=_sources([OSM_CREDIT, OSM_CREDIT])) == [
        "sources.geography.credits: duplicate credit © OpenStreetMap contributors"
    ]


def test_source_credits_must_be_sorted():
    assert _errors(_region(), sources=_sources([NATURAL_EARTH_CREDIT, OSM_CREDIT])) == [
        "sources.geography.credits: not sorted"
    ]


def test_odbl_credit_requires_database_license():
    assert _errors(_region(), sources=_sources([OSM_CREDIT], database_license=None)) == [
        "sources.geography.databaseLicense must be ODbL-1.0 iff an ODbL-1.0 credit is listed"
    ]


def test_database_license_requires_odbl_credit():
    assert _errors(_region(), sources=_sources([NATURAL_EARTH_CREDIT])) == [
        "sources.geography.databaseLicense must be ODbL-1.0 iff an ODbL-1.0 credit is listed"
    ]


def test_valid_sources_without_odbl_pass():
    assert _errors(_region(), sources=_sources([NATURAL_EARTH_CREDIT], database_license=None)) == []


def test_schema_refuses_a_source_credit_missing_a_key():
    credit = {key: value for key, value in OSM_CREDIT.items() if key != "citation"}
    assert first_error("region_map", _index(sources=_sources([credit]))) is not None


def test_schema_refuses_a_non_https_license_url():
    credit = OSM_CREDIT | {"licenseUrl": "http://example.org/license"}
    assert first_error("region_map", _index(sources=_sources([credit]))) is not None
