"""Optional `place` anchor on regional overviews (graph contract 9, additive)."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from the_music_tree_genre_graph import GenreGraph, GraphValidationError


@pytest.fixture
def payload():
    return json.loads((Path(__file__).parent / "fixtures/genre_graph/regional-v2.json").read_text())


def overview_node(payload, key):
    return next(item for item in payload["nodes"] if item["id"] == f"LOCAL:{key}")


def valid_place(**overrides):
    place = {
        "id": "Q42",
        "name": "Brittany",
        "kind": "cultural_region",
        "isOngoing": True,
        "enclosing": {"id": "Q142", "name": "France"},
    }
    place.update(overrides)
    return place


def test_place_on_overview_is_accepted_and_kept(payload):
    overview_node(payload, "brittany")["place"] = valid_place()
    graph = GenreGraph(payload)
    assert graph.to_payload() == payload
    assert graph.node("LOCAL:brittany")["place"] == valid_place()


def test_place_countries_are_accepted_and_kept(payload):
    place = valid_place(countries=[{"id": "Q142", "name": "France"}, {"id": "Q29", "name": "Spain"}])
    overview_node(payload, "brittany")["place"] = place
    graph = GenreGraph(payload)
    assert graph.to_payload() == payload
    assert graph.node("LOCAL:brittany")["place"] == place


def test_historical_place_with_bce_year_is_accepted(payload):
    overview_node(payload, "brittany")["place"] = valid_place(isOngoing=False, startYear=-10, endYear=1500)
    GenreGraph(payload)


def test_payload_without_place_is_still_accepted(payload):
    before = deepcopy(payload)
    assert GenreGraph(payload).to_payload() == before


def test_place_on_non_overview_is_rejected(payload):
    node = next(item for item in payload["nodes"] if item["id"] == "LOCAL:breton-rock")
    node["place"] = valid_place()
    with pytest.raises(GraphValidationError):
        GenreGraph(payload)


@pytest.mark.parametrize(
    "overrides",
    [
        {"isOngoing": True, "endYear": 1800},
        {"startYear": 0},
        {"endYear": 0, "isOngoing": False},
        {"id": "LOCAL:brittany"},
        {"id": "Q0"},
        {"kind": "village"},
        {"name": ""},
        {"enclosing": {"id": "Q142"}},
        {"countries": []},
        {"countries": [{"id": "Q142"}]},
        {"countries": [{"id": "LOCAL:france", "name": "France"}]},
        {"countries": [{"id": "Q142", "name": "France", "isoCode": "FR"}]},
        {"countries": [{"id": "Q142", "name": "France"}, {"id": "Q142", "name": "France"}]},
        {"countries": [{"id": "Q142", "name": "France"}, {"id": "Q142", "name": "French Republic"}]},
    ],
)
def test_invalid_place_is_rejected(payload, overrides):
    overview_node(payload, "brittany")["place"] = valid_place(**overrides)
    with pytest.raises(GraphValidationError):
        GenreGraph(payload)


def test_place_requires_is_ongoing(payload):
    place = valid_place()
    del place["isOngoing"]
    overview_node(payload, "brittany")["place"] = place
    with pytest.raises(GraphValidationError):
        GenreGraph(payload)
