import json
from pathlib import Path

import pytest
from the_music_tree_grow_contracts import first_error, region_map_graph_errors

FIXTURES = Path(__file__).parent / "fixtures" / "region_map"


def _parent(parent_id: str, relation: str = "political", start: int | None = None, end: int | None = None) -> dict:
    return {"id": parent_id, "relation": relation, "startYear": start, "endYear": end}


def _region(region_id: str, start: int | None = 1600, end: int | None = None, parents=(), **overrides) -> dict:
    """A drawn region; `drawingId`, `bbox` and `centroid` go null together for an undrawn one."""
    region = {
        "id": region_id,
        "name": region_id,
        "startYear": start,
        "endYear": end,
        "parents": list(parents),
        "drawingId": f"drawing-{region_id}",
        "bbox": [0, 0, 1, 1],
        "centroid": [0.5, 0.5],
        "overviewItemId": None,
        "inheritedOverviewItemId": None,
        "genres": [],
        "songCount": 1,
        "genreCount": 1,
    }
    return region | overrides


def _graph(regions: list[dict], **overrides) -> dict:
    return {
        "schemaVersion": 2,
        "buildYear": 2026,
        "minYear": 1600,
        "maxYear": 2000,
        "tileset": "0" * 64,
        "genreHomes": {},
        "sources": _sources([OSM_CREDIT, NATURAL_EARTH_CREDIT]),
        "regions": regions,
    } | overrides


def _errors(graph: dict) -> list[str]:
    assert first_error("region_map_graph", graph) is None
    return region_map_graph_errors(graph)


def _transfer(a_parent: dict, b_parent: dict) -> list[dict]:
    """X, alive from 1600, has A and B as political parents; A and B are themselves independent."""
    return [
        _region("A", parents=[_parent("world")]),
        _region("B", parents=[_parent("world")]),
        _region("X", parents=[a_parent, b_parent]),
    ]


def test_transfer_between_parents_is_valid_without_intrinsic_kind():
    regions = _transfer(_parent("A", end=1713), _parent("B", start=1713))

    assert _errors(_graph(regions)) == []


def test_transfer_from_the_world_is_valid():
    regions = _transfer(_parent("world", end=1713), _parent("B", start=1713))

    assert _errors(_graph(regions)) == []


def test_transfer_expressed_by_node_bounds_is_valid():
    regions = [
        _region("A", end=1713, parents=[_parent("world")]),
        _region("B", start=1713, parents=[_parent("world")]),
        _region("X", parents=[_parent("A"), _parent("B")]),
    ]

    assert _errors(_graph(regions)) == []


def test_simultaneous_parents_and_roles_are_valid():
    regions = [
        _region("W", parents=[_parent("world")]),
        _region("C", parents=[_parent("world", "cultural")]),
        _region("X", parents=[_parent("W"), _parent("C", "cultural")]),
        _region("Y", parents=[_parent("W", "point"), _parent("C", "cultural")]),
    ]

    assert _errors(_graph(regions)) == []


def test_end_only_and_shared_or_undrawn_regions_are_valid():
    regions = [
        _region("A", start=None, end=1713, parents=[_parent("world")]),
        _region("X", parents=[_parent("A"), _parent("world", start=1713)], drawingId=None, bbox=None, centroid=None),
        _region("Y", parents=[_parent("world")], drawingId="drawing-X", bbox=[0, 0, 1, 1], centroid=[0.5, 0.5]),
    ]

    assert _errors(_graph(regions)) == []


def test_disjoint_political_cycle_is_valid():
    regions = [
        _region("A", parents=[_parent("B", end=1700), _parent("world", start=1700)]),
        _region("B", parents=[_parent("world", end=1700), _parent("A", start=1700)]),
    ]

    assert _errors(_graph(regions)) == []


def test_overlapping_political_cycle_is_rejected():
    regions = [
        _region("A", parents=[_parent("B")]),
        _region("B", parents=[_parent("A")]),
    ]

    errors = _errors(_graph(regions))

    assert any("makes a cycle" in error for error in errors)


@pytest.mark.parametrize(
    ("regions", "expected"),
    [
        (
            [_region("A", parents=[_parent("world")]), _region("A", parents=[_parent("world")])],
            "is listed twice",
        ),
        ([_region("world", parents=[_parent("world")])], "world is reserved"),
        ([_region("A", parents=[_parent("Z")])], "parent 'Z' is not a region"),
        ([_region("A", parents=[_parent("A")])], "must not be its own parent"),
        (
            [_region("A", parents=[_parent("world", "point")])],
            "the world only takes political or cultural parents, got point",
        ),
        (
            [_region("A", start=1800, end=1700, parents=[_parent("world")])],
            "lifespan [1800, 1700) is empty or reversed",
        ),
        ([_region("A", parents=[_parent("world", start=1800, end=1700)])], "edge [1800, 1700) is empty or reversed"),
        ([_region("A", end=1700, parents=[_parent("world", start=1700)])], "effective interval [1700, 1700) to world"),
        ([_region("A", parents=[_parent("world", start=1700, end=1700)])], "edge [1700, 1700) is empty or reversed"),
    ],
)
def test_invalid_region_or_edge_is_rejected(regions, expected):
    errors = _errors(_graph(regions))

    assert any(expected in error for error in errors), errors


def test_inverted_selector_bounds_are_rejected():
    errors = _errors(_graph([_region("A", parents=[_parent("world")])], minYear=2000, maxYear=1600))

    assert errors == ["minYear 2000 is after maxYear 1600"]


def test_unknown_genre_home_is_rejected():
    errors = _errors(_graph([_region("A", parents=[_parent("world")])], genreHomes={"genre-x": ["Z"]}))

    assert errors == ["genreHomes name unknown regions: Z"]


def test_overview_must_be_a_non_tradition_genre_of_its_region():
    region = _region(
        "A",
        parents=[_parent("world")],
        overviewItemId="genre-x",
        genres=[{"itemId": "genre-x", "relation": "tradition"}],
    )

    errors = _errors(_graph([region]))

    assert any("overviewItemId 'genre-x' must be one of its non-tradition genres" in error for error in errors)


def test_drawing_must_be_all_null_or_all_set():
    errors = _errors(_graph([_region("A", parents=[_parent("world")], bbox=None)]))

    assert errors == ["drawingId, bbox and centroid must be all null (undrawn) or all set"]


def test_gap_after_the_last_parent_is_rejected():
    regions = [_region("A", parents=[_parent("world", end=1800)])]

    assert _errors(_graph(regions)) == ["no parent covers [1800, 2001)"]


def test_gap_before_the_first_parent_is_rejected():
    regions = [_region("A", parents=[_parent("world", start=1700)])]

    assert _errors(_graph(regions)) == ["no parent covers [1600, 1700)"]


def test_region_without_any_parent_is_rejected():
    regions = [_region("A")]

    assert _errors(_graph(regions)) == ["no parent covers [1600, 2001)"]


def test_gap_outside_the_selector_window_is_not_an_error():
    regions = [_region("A", parents=[_parent("world", end=1800)])]

    assert _errors(_graph(regions, maxYear=1799)) == []


def test_world_and_non_world_political_parents_may_not_overlap():
    regions = [
        _region("A", parents=[_parent("world")]),
        _region("X", parents=[_parent("world"), _parent("A", start=1700)]),
    ]

    errors = _errors(_graph(regions))

    assert errors == ["political world and non-world parents overlap at 1700"]


def test_same_parent_and_relation_may_not_overlap():
    regions = [
        _region("A", parents=[_parent("world")]),
        _region("X", parents=[_parent("A", end=1800), _parent("A", start=1700)]),
    ]

    errors = _errors(_graph(regions))

    assert errors == ["overlaps another political parent edge to A"]


def test_errors_do_not_depend_on_region_order():
    regions = [
        _region("Q2", parents=[_parent("Q2")]),
        _region("Q1", parents=[_parent("Q1")]),
    ]

    assert _errors(_graph(regions)) == _errors(_graph(list(reversed(regions))))


def test_composition_relation_is_rejected_by_the_schema():
    graph = _graph([_region("A", parents=[_parent("world", "composition")])])

    assert first_error("region_map_graph", graph) is not None


def test_schema_version_is_required():
    graph = _graph([_region("A", parents=[_parent("world")])])
    del graph["schemaVersion"]

    assert first_error("region_map_graph", graph) is not None


def test_top_level_cultural_area_without_members_is_valid():
    regions = [_region("Z", parents=[_parent("world", "cultural")])]

    assert _errors(_graph(regions)) == []


def test_nested_cultural_area_reaching_world_through_cultural_links_is_valid():
    regions = [
        _region("Z", parents=[_parent("world", "cultural")]),
        _region("Z2", parents=[_parent("Z", "cultural")]),
    ]

    assert _errors(_graph(regions)) == []


def test_area_whose_cultural_chain_ends_at_a_political_node_is_rejected():
    regions = [
        _region("C", parents=[_parent("world")]),
        _region("Z", parents=[_parent("C", "cultural")]),
    ]

    errors = _errors(_graph(regions))

    assert errors == ["no cultural chain to world holds for area Z at 1600"]


def test_political_and_point_roles_may_not_overlap():
    regions = [
        _region("A", parents=[_parent("world")]),
        _region("X", parents=[_parent("A"), _parent("A", "point")]),
    ]

    errors = _errors(_graph(regions))

    assert errors == ["political and point parents overlap at 1600"]


def test_selector_upper_bound_is_inclusive_for_coverage():
    regions = [
        _region("A", parents=[_parent("world")]),
        _region("X", parents=[_parent("A", end=1713)]),
    ]

    errors = _errors(_graph(regions, minYear=1713, maxYear=1713))

    assert errors == ["no parent covers [1713, 1714)"]


def test_selector_upper_bound_accepts_a_successor_in_the_bound_year():
    regions = _transfer(_parent("A", end=1713), _parent("B", start=1713))

    assert _errors(_graph(regions, minYear=1713, maxYear=1713)) == []


def _active_political_parents(graph: dict, region_id: str, year: int) -> list[str]:
    region = next(region for region in graph["regions"] if region["id"] == region_id)
    return sorted(
        parent["id"]
        for parent in region["parents"]
        if parent["relation"] == "political"
        and (parent["startYear"] is None or parent["startYear"] <= year)
        and (parent["endYear"] is None or year < parent["endYear"])
    )


def test_shared_transfer_fixture_is_valid_and_gives_a_then_b():
    graph = json.loads((FIXTURES / "transfer_1713.graph.json").read_text(encoding="utf-8"))

    assert first_error("region_map_graph", graph) is None
    assert region_map_graph_errors(graph) == []
    assert _active_political_parents(graph, "X", 1712) == ["A"]
    assert _active_political_parents(graph, "X", 1713) == ["B"]


def test_area_chain_gap_before_the_selector_window_is_not_an_error():
    regions = [
        _region(
            "Z0", start=1500, parents=[_parent("world", "cultural", end=1550), _parent("world", "cultural", start=1560)]
        ),
        _region("Z", start=1500, parents=[_parent("Z0", "cultural")]),
    ]

    assert _errors(_graph(regions, minYear=1600, maxYear=2000)) == []


def test_area_chain_broken_at_the_selector_start_is_reported_there():
    regions = [
        _region(
            "Z0",
            start=1500,
            parents=[_parent("world", "cultural", end=1550), _parent("world", "political", start=1550)],
        ),
        _region("Z", start=1500, parents=[_parent("Z0", "cultural")]),
    ]

    assert _errors(_graph(regions, minYear=1600, maxYear=2000)) == [
        "no cultural chain to world holds for area Z at 1600"
    ]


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


def _transfer_graph(**overrides) -> dict:
    return _graph(_transfer(_parent("A", end=1713), _parent("B", start=1713)), **overrides)


def test_sources_are_required_in_version_two():
    graph = _transfer_graph()
    del graph["sources"]
    assert first_error("region_map_graph", graph) is not None


def test_valid_sources_pass_in_version_two():
    assert _errors(_transfer_graph(sources=_sources([OSM_CREDIT, NATURAL_EARTH_CREDIT]))) == []


def test_duplicate_source_credit_is_refused_in_version_two():
    assert _errors(_transfer_graph(sources=_sources([OSM_CREDIT, OSM_CREDIT]))) == [
        "sources.geography.credits: duplicate credit © OpenStreetMap contributors"
    ]


def test_source_credits_must_be_sorted_in_version_two():
    assert _errors(_transfer_graph(sources=_sources([NATURAL_EARTH_CREDIT, OSM_CREDIT]))) == [
        "sources.geography.credits: not sorted"
    ]


def test_odbl_credit_requires_database_license_in_version_two():
    assert _errors(_transfer_graph(sources=_sources([OSM_CREDIT], database_license=None))) == [
        "sources.geography.databaseLicense must be ODbL-1.0 iff an ODbL-1.0 credit is listed"
    ]
