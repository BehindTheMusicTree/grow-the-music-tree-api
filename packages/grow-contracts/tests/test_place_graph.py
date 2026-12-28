import gzip
import json
from pathlib import Path

import pytest
from the_music_tree_grow_contracts import place_graph_parts
from the_music_tree_grow_contracts.vectors import load_overview_path_vectors

REPO_ROOT = Path(__file__).resolve().parents[3]
PERF_INDEX = REPO_ROOT / "perf" / "fixtures" / "region_map_index.json.gz"


def _v1_region(region_id: str, **overrides) -> dict:
    region = {
        "id": region_id,
        "kind": "admin_unit",
        "parentId": "world",
        "childIds": [],
        "zoneIds": [],
        "cityIds": [],
        "overviewItemId": None,
        "genres": [],
    }
    region.update(overrides)
    return region


def test_version_1_edges_come_from_the_navigation():
    index = {
        "regions": [
            _v1_region(
                "Q1",
                kind="country",
                overviewItemId="Q900",
                childIds=["Q2", "Q4"],
                genres=[{"itemId": "Q50", "relation": "regional"}],
            ),
            _v1_region("Q2", parentId="Q1", zoneIds=["Q9"]),
            _v1_region("Q9", kind="zone", parentId=None, childIds=["Q2"]),
            _v1_region("Q3", kind="city", parentId="Q4"),
            _v1_region("Q4", parentId="Q1", cityIds=["Q3"], genres=[{"itemId": "Q51", "relation": "tradition"}]),
        ]
    }

    parts = place_graph_parts(index)

    assert parts.edges == (
        ("Q2", "Q1", None, None),
        ("Q4", "Q1", None, None),
        ("Q2", "Q9", None, None),
        ("Q3", "Q4", None, None),
    )
    assert parts.overviews == {"Q1": "Q900"}
    assert parts.listed_genres == {"Q50": frozenset({"Q1"})}
    assert parts.spans["Q1"] == (None, None)


def test_version_1_nested_zones_give_immediate_parents_only():
    case = next(case for case in load_overview_path_vectors()["cases"] if case["id"] == "nested-zones")

    edges = place_graph_parts(case["index"]).edges

    assert [[child, parent] for child, parent, _, _ in edges] == case["expectedEdges"]


def test_version_2_keeps_dated_parents_and_drops_the_world():
    index = {
        "schemaVersion": 2,
        "regions": [
            {
                "id": "Q5@1918",
                "startYear": 1918,
                "endYear": 1991,
                "overviewItemId": None,
                "genres": [{"itemId": "Q60", "relation": "regional"}],
                "parents": [
                    {"id": "world", "relation": "political", "startYear": None, "endYear": None},
                    {"id": "Q6", "relation": "political", "startYear": 1918, "endYear": None},
                ],
            },
            {
                "id": "Q6",
                "startYear": None,
                "endYear": None,
                "overviewItemId": "Q901",
                "genres": [{"itemId": "Q61", "relation": "tradition"}],
                "parents": [],
            },
        ],
    }

    parts = place_graph_parts(index)

    assert parts.edges == (("Q5@1918", "Q6", 1918, None),)
    assert parts.spans["Q5@1918"] == (1918, 1991)
    assert parts.overviews == {"Q6": "Q901"}
    assert parts.listed_genres == {"Q60": frozenset({"Q5@1918"})}


def test_version_2_parents_without_dates_give_unbounded_edges():
    index = {
        "schemaVersion": 2,
        "regions": [
            {
                "id": "Q5",
                "startYear": 1918,
                "endYear": 1991,
                "overviewItemId": None,
                "genres": [],
                "parents": [{"id": "Q6", "relation": "political"}, {"id": "world", "relation": "cultural"}],
            }
        ],
    }

    assert place_graph_parts(index).edges == (("Q5", "Q6", None, None),)


def test_unsupported_version_raises():
    with pytest.raises(ValueError, match="unsupported region map schemaVersion 3"):
        place_graph_parts({"schemaVersion": 3, "regions": []})


def test_version_1_fixture_gives_a_valid_acyclic_graph_without_self_links():
    with gzip.open(PERF_INDEX, "rt", encoding="utf-8") as handle:
        parts = place_graph_parts(json.load(handle))

    assert parts.edges
    assert all(child != parent for child, parent, _, _ in parts.edges)

    parents: dict[str, set[str]] = {}
    for child, parent, _, _ in parts.edges:
        parents.setdefault(child, set()).add(parent)

    # Plain DFS: a cycle in the place graph would make PlaceGraph raise in geography.
    state: dict[str, int] = {}

    def visit(node: str) -> None:
        state[node] = 1
        for parent in parents.get(node, ()):
            assert state.get(parent) != 1, f"cycle through {parent}"
            if parent not in state:
                visit(parent)
        state[node] = 2

    for node in list(parents):
        if node not in state:
            visit(node)
