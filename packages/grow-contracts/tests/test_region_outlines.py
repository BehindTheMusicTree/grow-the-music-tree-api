"""The delivered outlines document and the fingerprint of what draws a place."""

import copy

import pytest
from the_music_tree_grow_contracts import OUTLINE_STATES, drawing_fingerprints, load_schema, region_outlines_errors
from the_music_tree_grow_contracts.vectors import load_place_reference_fixture

PLACES = load_place_reference_fixture()["places"]
SHA = "0" * 64
DOCUMENT = {
    "schemaVersion": 1,
    "edition": {"number": 1, "sha256": SHA},
    "tileset": SHA,
    "outlines": {"Q46": {"sha256": SHA, "areaM2": 10}},
}


def changed(place_id, **changes):
    places = copy.deepcopy(PLACES)
    for field, value in changes.items():
        if field in ("definition", "complete", "units"):
            places[place_id]["recipe"][field] = value
        else:
            places[place_id][field] = value
    before, after = drawing_fingerprints(PLACES), drawing_fingerprints(places)
    return {key for key in places if before[key] != after[key]}


def test_a_change_that_draws_nothing_keeps_the_fingerprints():
    assert changed("Q46", label="Renamed", startYear=1, definition="Reworded.", complete=False) == set()


def test_the_wikidata_references_keep_the_fingerprints():
    assert changed("Q46", identifiers={**PLACES["Q46"]["identifiers"], "wikidata": ["Q1"]}) == set()


def test_a_recipe_change_reaches_the_places_built_from_it():
    member = PLACES["Q46"]["recipe"]["members"][0]
    outline = changed(member, identifiers={"naturalEarth": ["1159320000"], "iso": [], "wikidata": []})

    assert {member, "Q46"} <= outline


def test_ending_a_place_drawn_from_natural_earth_changes_its_fingerprint():
    ended = next(k for k, v in PLACES.items() if v["identifiers"]["naturalEarth"] and v["endYear"] is None)

    assert ended in changed(ended, endYear=1900)


def test_ending_a_place_without_natural_earth_keeps_the_fingerprints():
    member = next(k for k, v in PLACES.items() if not v["identifiers"]["naturalEarth"] and v["endYear"] is None)

    assert changed(member, endYear=1900) == set()


def test_a_period_change_reaches_its_place_only():
    member = PLACES["Q46"]["recipe"]["members"][0]
    period = {"name": "A", "fromYear": 1, "toYear": 2, "definition": "Why.", "masks": []}

    assert changed(member, periodOutlines=[period]) == {member}
    assert changed("Q46", periodOutlines=[]) == {"Q46"}


def test_a_retired_place_is_not_fingerprinted():
    places = {**PLACES, "Q999999": {"label": "Retired stub"}}

    assert "Q999999" not in drawing_fingerprints(places, retired={"Q999999"})


def test_a_place_built_from_itself_is_refused():
    places = copy.deepcopy(PLACES)
    places["Q46"]["recipe"]["members"] = ["Q46"]

    with pytest.raises(ValueError, match="built from itself"):
        drawing_fingerprints(places)


def test_a_valid_document():
    assert region_outlines_errors(DOCUMENT) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"schemaVersion": 2},
        {"edition": {"number": 0, "sha256": SHA}},
        {"tileset": "a"},
        {"outlines": {}},
        {"outlines": {"Q46": {"sha256": SHA, "areaM2": 1.5}}},
    ],
)
def test_a_malformed_document_is_refused(changes):
    assert region_outlines_errors({**DOCUMENT, **changes}) != []


@pytest.mark.parametrize(
    ("name", "definition"),
    [("region_map", "country"), ("region_map", "admin_unit"), ("region_map", "zone"), ("region_map_graph", "region")],
)
def test_region_schemas_accept_the_outline_states(name, definition):
    schema = load_schema(name)["definitions"][definition]

    assert schema["properties"]["outline"] == {"enum": list(OUTLINE_STATES)}
    assert "outline" not in schema["required"]
