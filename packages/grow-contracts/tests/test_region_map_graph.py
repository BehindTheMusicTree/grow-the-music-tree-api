import json
from pathlib import Path

import pytest
from the_music_tree_grow_contracts import first_error, parent_coverage_gaps, region_map_graph_errors

FIXTURES = Path(__file__).parent / "fixtures" / "region_map"
TRANSFER = json.loads((FIXTURES / "transfer_1713.graph.json").read_text(encoding="utf-8"))


def _parent(parent_id: str, relation: str = "political") -> dict:
    return {"id": parent_id, "relation": relation}


def _region(region_id: str, kind: str, start: int | None = 1600, end: int | None = None, parents=(), **overrides):
    """A drawn region; `drawingId`, `bbox` and `centroid` go null together for an undrawn one."""
    region = {
        "id": region_id,
        "name": region_id,
        "kind": kind,
        "startYear": start,
        "endYear": end,
        "parents": list(parents),
        "drawingId": f"drawing-{region_id}",
        "bbox": [0, 0, 1, 1],
        "centroid": [0.5, 0.5],
        "overviewItemId": None,
        "inheritedOverviewItemId": None,
        "genres": [],
        "songCount": 0,
        "genreCount": 0,
    }
    return region | overrides


def _graph(regions: list[dict], **overrides) -> dict:
    return {
        "schemaVersion": 2,
        "buildYear": 2026,
        "minYear": 1600,
        "maxYear": 2026,
        "tileset": "0" * 64,
        "genreHomes": {},
        "sources": _sources([OSM_CREDIT, NATURAL_EARTH_CREDIT]),
        "regions": regions,
    } | overrides


def _errors(graph: dict) -> list[str]:
    assert first_error("region_map_graph", graph) is None
    return region_map_graph_errors(graph)


def _region_by_id(graph: dict, region_id: str) -> dict:
    return next(region for region in graph["regions"] if region["id"] == region_id)


def _active_parents(graph: dict, region_id: str, year: int) -> list[str]:
    """`child→parent` for the links holding in `year`: both endpoints exist then, `world` always does."""
    nodes = {r["id"]: r for r in graph["regions"]}
    region = nodes[region_id]
    if not _holds(region, year):
        return []
    return [
        f"{region_id}→{parent['id']}"
        for parent in region["parents"]
        if parent["id"] == "world" or _holds(nodes[parent["id"]], year)
    ]


def _holds(region: dict, year: int) -> bool:
    start, end = region["startYear"], region["endYear"]
    return (start is None or start <= year) and (end is None or year < end)


def _fixture() -> dict:
    return json.loads(json.dumps(TRANSFER))


def test_shared_transfer_fixture_is_valid():
    assert _errors(_fixture()) == []


def test_shared_transfer_fixture_projects_both_sides_of_the_transfer():
    graph = _fixture()
    assert _active_parents(graph, "C@1600", 1712) == ["C@1600→A"]
    assert _active_parents(graph, "C@1713", 1712) == []
    assert _active_parents(graph, "C@1713", 1713) == ["C@1713→V"]
    assert _active_parents(graph, "C@1600", 1713) == []
    assert _active_parents(graph, "P", 1712) == ["P→C@1600"]
    assert _active_parents(graph, "P", 1713) == ["P→C@1713"]
    assert _active_parents(graph, "S", 1899) == ["S→M", "S→R"]
    assert _active_parents(graph, "V", 2026) == ["V→M"]
    assert _active_parents(graph, "C@1713", 1899) == ["C@1713→V"]
    assert _active_parents(graph, "C@1713", 1900) == []


def test_every_kind_round_trips_and_is_required():
    assert {region["kind"] for region in _fixture()["regions"]} == {
        "macro_region",
        "country",
        "subdivision",
        "cultural_region",
        "city",
        "district",
    }
    for region in _fixture()["regions"]:
        broken = _fixture()
        del _region_by_id(broken, region["id"])["kind"]
        assert first_error("region_map_graph", broken) is not None


@pytest.mark.parametrize("kind", [None, "continent", "historical_region"])
def test_null_or_unknown_kind_is_rejected(kind):
    graph = _fixture()
    _region_by_id(graph, "A")["kind"] = kind
    assert first_error("region_map_graph", graph) is not None


@pytest.mark.parametrize("bound", ["startYear", "endYear"])
@pytest.mark.parametrize("value", [None, 1713])
def test_parent_reference_with_a_bound_is_rejected_even_when_null(bound, value):
    graph = _fixture()
    _region_by_id(graph, "A")["parents"][0][bound] = value
    assert first_error("region_map_graph", graph) is not None


def test_combined_errors_come_in_a_stable_order():
    graph = _fixture()
    _region_by_id(graph, "A")["parents"] = [_parent("world", "cultural")]
    _region_by_id(graph, "C@1713")["parents"] = [_parent("C@1600")]
    _region_by_id(graph, "S")["parents"] = []
    assert _errors(graph) == [
        "A.parents[0]: a country must not be a child of world",
        "C@1713.parents: no parent covers [1713, 1900)",
        "C@1713.parents[0]: effective interval [1713, 1713) to C@1600 is empty",
        "S.parents: no parent covers [1600, 2027)",
    ]


def test_duplicate_parent_entry_is_rejected_by_the_schema():
    graph = _fixture()
    _region_by_id(graph, "A")["parents"] = [_parent("M", "cultural"), _parent("M", "cultural")]
    assert first_error("region_map_graph", graph) is not None


def test_world_takes_only_macro_regions_and_cultural_regions():
    graph = _fixture()
    _region_by_id(graph, "C@1600")["parents"] = [_parent("world", "cultural")]
    assert "C@1600.parents[0]: a subdivision must not be a child of world" in _errors(graph)


def test_world_takes_no_political_parent():
    graph = _fixture()
    _region_by_id(graph, "M")["parents"] = [_parent("world", "political")]
    assert _errors(graph) == ["M.parents[0]: the world only takes cultural parents, got political"]


def test_point_relation_is_rejected_by_the_schema():
    graph = _fixture()
    _region_by_id(graph, "P")["parents"][0]["relation"] = "point"
    assert first_error("region_map_graph", graph) == (
        "regions/4/parents/0/relation: 'point' is not one of ['political', 'cultural']"
    )


@pytest.mark.parametrize("relation", ["political", "cultural"])
def test_city_takes_either_relation_even_under_a_city(relation):
    graph = _urban_graph(
        _region("NYC2", "city", start=1624, parents=[_parent("NYC", relation)]),
        _region("NYC3", "city", start=1624, parents=[_parent("NY", relation)]),
    )
    assert _errors(graph) == []


def _urban_graph(*regions: dict) -> dict:
    return _graph(
        [
            _region("M", "macro_region", parents=[_parent("world", "cultural")]),
            _region("NY", "subdivision", parents=[_parent("M", "cultural")]),
            _region("NYC", "city", start=1624, parents=[_parent("NY")]),
            *regions,
        ]
    )


NEEDS_URBAN_PARENT = "BK.parents: a district needs a city or a district among its parents"


@pytest.mark.parametrize(
    ("parents", "errors"),
    [
        (["NYC", "NY"], []),
        (["NYC"], ["BK.parents: no parent covers [1600, 1624)"]),
        (["NY"], [NEEDS_URBAN_PARENT]),
        ([], [NEEDS_URBAN_PARENT, "BK.parents: no parent covers [1600, 2027)"]),
    ],
)
def test_district_needs_an_urban_parent_but_not_only_urban_parents(parents, errors):
    graph = _urban_graph(_region("BK", "district", parents=[_parent(parent_id) for parent_id in parents]))
    assert _errors(graph) == errors


@pytest.mark.parametrize(
    ("parent_id", "error"),
    [
        ("NYCX", "BK.parents[0]: parent 'NYCX' is not a region"),
        ("BK", "BK.parents[0]: must not be its own parent"),
    ],
)
def test_district_with_a_broken_link_reports_only_that_link(parent_id, error):
    graph = _urban_graph(_region("BK", "district", parents=[_parent(parent_id), _parent("NY")]))
    assert _errors(graph) == [error]


def test_district_may_sit_under_a_district():
    graph = _urban_graph(
        _region("BK", "district", parents=[_parent("NYC"), _parent("NY")]),
        _region("WB", "district", parents=[_parent("BK", "cultural")]),
    )
    assert _errors(graph) == []


def test_district_and_city_parent_errors_come_in_a_stable_order():
    graph = _urban_graph(
        _region("BK", "district", parents=[_parent("world", "cultural")]),
        _region("Z", "subdivision", end=1624, parents=[_parent("NYC")]),
    )
    assert _errors(graph) == [
        NEEDS_URBAN_PARENT,
        "BK.parents[0]: a district must not be a child of world",
        "Z.parents: no parent covers [1600, 1624)",
        "Z.parents[0]: a subdivision must not be a child of the city NYC",
        "Z.parents[0]: effective interval [1624, 1624) to NYC is empty",
    ]


def test_country_and_subdivision_may_share_a_macro_region():
    graph = _fixture()
    assert _active_parents(graph, "V", 1800) == ["V→M"]
    assert _active_parents(graph, "S", 1800) == ["S→M", "S→R"]


def test_undrawn_and_end_only_regions_are_valid():
    graph = _fixture()
    assert _region_by_id(graph, "S")["drawingId"] is None
    _region_by_id(graph, "A")["startYear"] = None
    _region_by_id(graph, "A")["endYear"] = 2000
    assert _errors(graph) == []


@pytest.mark.parametrize("region_id", ["M", "R"])
def test_macro_and_cultural_regions_take_optional_years(region_id):
    graph = _fixture()
    assert _region_by_id(graph, region_id)["startYear"] is None
    assert _errors(graph) == []
    _region_by_id(graph, region_id).update(startYear=1500, endYear=2100)
    assert _errors(graph) == []


@pytest.mark.parametrize("bound", ["startYear", "endYear"])
def test_non_integer_year_is_rejected(bound):
    graph = _fixture()
    _region_by_id(graph, "R")[bound] = "1700"
    assert first_error("region_map_graph", graph) is not None


def test_drawing_must_be_all_null_or_all_set():
    graph = _fixture()
    _region_by_id(graph, "S")["bbox"] = [0, 0, 1, 1]
    assert _errors(graph) == ["S.drawingId: drawingId, bbox and centroid must be all null (undrawn) or all set"]


def test_inverted_lifespan_is_rejected():
    graph = _fixture()
    _region_by_id(graph, "C@1600")["endYear"] = 1500
    assert "C@1600.span: lifespan [1600, 1500) is empty or reversed" in _errors(graph)


def test_region_without_a_parent_in_a_past_year_is_rejected():
    graph = _fixture()
    graph["regions"].append(_region("E", "subdivision", start=2016, parents=[_parent("M", "cultural")]))
    graph["regions"].append(_region("D", "subdivision", start=1790, parents=[_parent("E")]))
    assert "D.parents: no parent covers [1790, 2016)" in _errors(graph)


def test_higher_parent_kept_next_to_a_nearer_one_is_valid():
    graph = _fixture()
    graph["regions"].append(_region("E", "subdivision", start=2016, parents=[_parent("M", "cultural")]))
    graph["regions"].append(_region("D", "subdivision", start=1790, parents=[_parent("A"), _parent("E")]))
    assert _errors(graph) == []


def test_gap_between_two_parents_is_rejected():
    graph = _fixture()
    graph["regions"].append(_region("E", "subdivision", start=1600, end=1700, parents=[_parent("M", "cultural")]))
    graph["regions"].append(_region("F", "subdivision", start=1750, parents=[_parent("M", "cultural")]))
    graph["regions"].append(_region("D", "subdivision", start=1600, parents=[_parent("E"), _parent("F")]))
    assert _errors(graph) == ["D.parents: no parent covers [1700, 1750)"]


def test_every_gap_of_a_region_is_reported_in_one_message():
    graph = _fixture()
    graph["regions"].append(_region("E", "subdivision", start=1650, end=1700, parents=[_parent("M", "cultural")]))
    graph["regions"].append(_region("F", "subdivision", start=1750, end=1800, parents=[_parent("M", "cultural")]))
    graph["regions"].append(_region("D", "subdivision", start=None, parents=[_parent("F"), _parent("E")]))
    assert _errors(graph) == ["D.parents: no parent covers [1600, 1650), [1700, 1750), [1800, 2027)"]


def _node(region_id: str, start: int | None, end: int | None, *parent_ids: str) -> dict:
    return {"id": region_id, "startYear": start, "endYear": end, "parents": [{"id": p} for p in parent_ids]}


def test_parent_coverage_gaps_reads_minimal_regions():
    regions = [
        _node("E", 1650, 1700, "world"),
        _node("F", 1750, 1800, "world"),
        _node("D", None, None, "F", "E", "D", "Unknown"),
        _node("G", 1650, 1690, "E", "world"),
    ]
    assert parent_coverage_gaps(regions, min_year=1600, max_year=2026) == {
        "D": [(1600, 1650), (1700, 1750), (1800, 2027)]
    }


def test_parent_coverage_gaps_ignores_empty_effective_intervals_and_accepts_overlaps():
    regions = [
        _node("A", 1600, 1800, "world"),
        _node("B", 1700, None, "world"),
        _node("C", 1900, 1950, "world"),
        _node("D", 1600, 1900, "A", "B"),
        _node("E", 1600, 1700, "C"),
    ]
    assert parent_coverage_gaps(regions, min_year=1600, max_year=2026) == {"E": [(1600, 1700)]}


def test_parent_coverage_gaps_refuses_a_duplicate_region():
    with pytest.raises(ValueError, match="'A' is listed twice"):
        parent_coverage_gaps([_node("A", None, None), _node("A", None, None)], min_year=1600, max_year=2026)


def test_cycle_through_nodes_is_rejected_whatever_the_years():
    graph = _graph(
        [
            _region("A", "country", parents=[_parent("B")]),
            _region("B", "country", parents=[_parent("A")]),
        ]
    )
    assert "B.parents[0]: political parent A makes a cycle at 1600" in _errors(graph)


def test_cycle_limited_to_one_period_is_rejected():
    graph = _graph(
        [
            _region("A", "country", parents=[_parent("M", "cultural"), _parent("B")]),
            _region("B", "country", start=1700, end=1800, parents=[_parent("A")]),
            _region("M", "macro_region", parents=[_parent("world", "cultural")]),
        ]
    )
    assert _errors(graph) == ["B.parents[0]: political parent A makes a cycle at 1700"]


def test_links_that_never_hold_together_are_not_a_cycle():
    macro = _parent("M", "cultural")
    graph = _graph(
        [
            _region("A", "country", start=1600, end=1700, parents=[_parent("B"), macro]),
            _region("B", "country", parents=[_parent("C"), macro]),
            _region("C", "country", start=1800, parents=[_parent("D"), macro]),
            _region("D", "country", parents=[_parent("A"), macro]),
            _region("M", "macro_region", parents=[_parent("world", "cultural")]),
        ]
    )
    assert _errors(graph) == []


def test_two_periods_of_a_region_may_have_two_kinds():
    graph = _fixture()
    _region_by_id(graph, "C@1713")["kind"] = "country"
    assert _errors(graph) == []


def test_unresolved_lineage_member_is_rejected():
    graph = _fixture()
    _region_by_id(graph, "C@1713")["members"][0]["id"] = "C@1500"
    assert _errors(graph) == ["C@1713.members: member 'C@1500' is not a region"]


def test_cultural_region_inside_an_administrative_chain_is_valid():
    graph = _graph(
        [
            _region("Q12130", "subdivision", parents=[_parent("Q327", "cultural"), _parent("Q212429")]),
            _region("Q327", "cultural_region", parents=[_parent("Q212429", "cultural")]),
            _region("Q212429", "subdivision", parents=[_parent("Q142")]),
            _region("Q142", "country", parents=[_parent("Q46", "cultural")]),
            _region("Q46", "macro_region", parents=[_parent("world", "cultural")]),
        ]
    )
    assert _errors(graph) == []


def test_errors_do_not_depend_on_region_order():
    graph = _fixture()
    graph["regions"].reverse()
    assert _errors(graph) == []
    _region_by_id(graph, "A")["parents"] = [_parent("world", "cultural")]
    _region_by_id(graph, "S")["parents"] = []
    forward = _errors(graph)
    graph["regions"].reverse()
    assert _errors(graph) == forward


def test_lineage_member_listed_twice_is_rejected():
    graph = _fixture()
    _region_by_id(graph, "C@1713")["members"] = [
        _region_by_id(graph, "C@1713")["members"][0],
        _region_by_id(graph, "C@1713")["members"][0],
        _region_by_id(graph, "C@1713")["members"][1],
    ]
    assert _errors(graph) == ["C@1713.members: lists a member twice"]


def test_lineage_members_must_match_their_regions_and_end_with_the_region():
    graph = _fixture()
    _region_by_id(graph, "C@1713")["members"][1]["endYear"] = 1800
    _region_by_id(graph, "C@1713")["members"].reverse()
    errors = _errors(graph)
    assert "C@1713.members: member 'C@1713' dates differ from its region" in errors
    assert "C@1713.members: the last member must be the region itself" in errors
    assert "C@1713.members: members are not in chronological order" in errors


def test_valid_period_reference_is_accepted():
    graph = _fixture()
    _region_by_id(graph, "C@1713")["periodIds"] = ["C@1600"]
    assert _errors(graph) == []


def test_unresolved_period_reference_is_rejected():
    graph = _fixture()
    _region_by_id(graph, "C@1600")["periodIds"] = ["C@1500"]
    assert _errors(graph) == ["C@1600.periodIds: period 'C@1500' is not a region"]


def test_build_year_must_be_inside_the_selector_window():
    graph = _fixture() | {"buildYear": 2030}
    assert _errors(graph) == ["buildYear 2030 is outside [minYear, maxYear]"]


def test_selector_bounds_are_inclusive_and_coverage_runs_to_max_year_plus_one():
    graph = _fixture()
    _region_by_id(graph, "M")["endYear"] = 2026
    errors = _errors(graph)
    assert "A.parents: no parent covers [2026, 2027)" in errors
    assert "V.parents: no parent covers [2026, 2027)" in errors


def test_inverted_selector_bounds_are_rejected():
    assert "minYear 1800 is after maxYear 1700" in _errors(_fixture() | {"minYear": 1800, "maxYear": 1700})


def test_unknown_genre_home_is_rejected():
    graph = _fixture() | {"genreHomes": {"Q1": ["Nowhere"]}}
    assert _errors(graph) == ["Q1.genreHomes: genreHomes name unknown regions: Nowhere"]


def test_overview_must_be_a_non_tradition_genre_of_its_region():
    graph = _fixture()
    _region_by_id(graph, "A")["overviewItemId"] = "Q2"
    assert _errors(graph) == ["A.overviewItemId: overviewItemId 'Q2' must be one of its non-tradition genres"]


def test_duplicate_region_id_is_rejected():
    graph = _fixture()
    graph["regions"].append(_region("A", "country", parents=[_parent("M", "cultural")]))
    assert "A.id: is listed twice" in _errors(graph)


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


def test_sources_are_required_in_version_two():
    graph = _fixture()
    del graph["sources"]
    assert first_error("region_map_graph", graph) is not None


def test_valid_sources_pass_in_version_two():
    assert _errors(_fixture() | {"sources": _sources([OSM_CREDIT, NATURAL_EARTH_CREDIT])}) == []


def test_duplicate_source_credit_is_refused_in_version_two():
    assert _errors(_fixture() | {"sources": _sources([OSM_CREDIT, OSM_CREDIT])}) == [
        "sources.geography.credits: duplicate credit © OpenStreetMap contributors"
    ]


def test_source_credits_must_be_sorted_in_version_two():
    assert _errors(_fixture() | {"sources": _sources([NATURAL_EARTH_CREDIT, OSM_CREDIT])}) == [
        "sources.geography.credits: not sorted"
    ]


def test_odbl_credit_requires_database_license_in_version_two():
    assert _errors(_fixture() | {"sources": _sources([OSM_CREDIT], database_license=None)}) == [
        "sources.geography.databaseLicense must be ODbL-1.0 iff an ODbL-1.0 credit is listed"
    ]


def _historical_graph(periods: list[list[int]] | None = None, start: int | None = 1700, end: int | None = 1900) -> dict:
    world = [_parent("world", "cultural")]
    region = _region("M", "macro_region", start, end, world)
    if periods is not None:
        region["outlinePeriods"] = periods
    graph = _graph(
        [region, _region("N", "macro_region", None, None, world)],
        historicalTileset="1" * 64,
        historicalAttribution="Cliopatria, CC BY 4.0",
        minYear=1700,
        maxYear=1899,
        buildYear=1899,
    )
    return graph


@pytest.mark.parametrize(
    "periods",
    [None, [[1700, 1900]], [[1700, 1750], [1750, 1800]], [[1710, 1720], [1800, 1850]]],
    ids=["undrawn", "whole_lifespan", "touching", "gap"],
)
def test_outline_periods_inside_the_region_are_accepted(periods):
    assert _errors(_historical_graph(periods)) == []


def test_outline_periods_of_a_region_with_open_bounds_are_unbounded():
    assert _errors(_historical_graph([[-500, 2100]], start=None, end=None)) == []


def test_outline_periods_are_accepted_on_an_undrawn_region():
    graph = _historical_graph([[1700, 1800]])
    _region_by_id(graph, "M").update(drawingId=None, bbox=None, centroid=None)
    assert _errors(graph) == []


@pytest.mark.parametrize("field", ["historicalTileset", "historicalAttribution"])
def test_historical_tileset_and_attribution_go_together(field):
    graph = _historical_graph()
    del graph[field]
    assert _errors(graph) == ["historicalTileset and historicalAttribution must be given together"]


def test_outline_periods_require_the_historical_tileset():
    graph = _historical_graph([[1700, 1800]])
    del graph["historicalTileset"], graph["historicalAttribution"]
    assert _errors(graph) == ["M.outlinePeriods: needs historicalTileset"]


@pytest.mark.parametrize(
    ("periods", "messages"),
    [
        ([[1750, 1750]], ["[1750, 1750) is empty or reversed"]),
        ([[1800, 1750]], ["[1800, 1750) is empty or reversed"]),
        ([[1800, 1850], [1700, 1750]], ["[1700, 1750) starts before [1800, 1850) ends"]),
        ([[1700, 1800], [1799, 1850]], ["[1799, 1850) starts before [1700, 1800) ends"]),
        ([[1699, 1750]], ["[1699, 1750) is outside the region's [1700, 1900)"]),
        ([[1850, 1901]], ["[1850, 1901) is outside the region's [1700, 1900)"]),
    ],
    ids=["empty", "reversed", "unordered", "overlapping", "before_start", "after_end"],
)
def test_invalid_outline_periods_are_reported(periods, messages):
    assert _errors(_historical_graph(periods)) == [f"M.outlinePeriods: {message}" for message in messages]


@pytest.mark.parametrize(
    "changes",
    [{"historicalTileset": "A" * 64}, {"historicalAttribution": ""}],
    ids=["bad_sha", "empty_attribution"],
)
def test_schema_refuses_a_bad_historical_root_field(changes):
    assert first_error("region_map_graph", _historical_graph() | changes) is not None


@pytest.mark.parametrize("periods", [[], [[1700]], [[1700, 1750, 1800]], [["1700", 1750]]])
def test_schema_refuses_malformed_outline_periods(periods):
    assert first_error("region_map_graph", _historical_graph(periods)) is not None
