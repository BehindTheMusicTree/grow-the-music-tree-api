"""Gold region map export (index, hidden regions, synthesized overview alerts): grow validates each file against its
own JSON Schema at import time.

The samples are the integration test's documents, with one fully populated region: every schema property appears in them,
they are schema-valid, and grow stores them.
"""

import pytest
from jsonschema import Draft7Validator
from the_music_tree_grow_contracts import first_error, load_schema, region_map_index_errors

from tests.integration.region_map.test_region_map import ALERT, GENRE, HIDDEN, TRADITION, _index, _member, _region
from tests.utils.json_schema import keys_used, property_names

FULL_REGION = _region(
    "Q142",
    isoCode="FR",
    childIds=["Q90"],
    zoneIds=["Q91"],
    cityIds=["Q90"],
    mainBbox=[0, 0, 1, 1],
    startYear=1800,
    members=[_member("Q93", 1800, 1900), _member("Q142", 1900)],
    genres=[{"itemId": GENRE, "relation": "global"}, {"itemId": TRADITION, "relation": "tradition"}],
)
SAMPLES = {
    "region_map": _index(
        [
            FULL_REGION,
            _region("Q90", kind="city", parentId="Q142"),
            _region("Q91", kind="zone", parentId="Q142", periodIds=["Q93"]),
            _region("Q92", kind="admin_unit", parentId="Q142", startYear=1950, endYear=2000),
            _region("Q93", startYear=1800, endYear=1900, members=None),
        ],
        worldChildIds=["Q142", "Q93"],
        worldZoneIds=["Q91"],
        genreHomes={GENRE: ["Q142"]},
    ),
    "hidden_regions": {"regions": [HIDDEN]},
    "synthesized_overview_alerts": {"alerts": [ALERT]},
}


@pytest.mark.parametrize("name", SAMPLES)
def test_sample_covers_every_schema_property(name):
    # `genreHomes` is keyed by genre id: its keys are data, not properties.
    sample = {key: {} if key == "genreHomes" else value for key, value in SAMPLES[name].items()}
    schema = load_schema(name)
    if name == "region_map":
        # Keep the legacy sample without sources; the package tests exercise that optional block.
        schema = {
            **schema,
            "properties": {k: v for k, v in schema["properties"].items() if k != "sources"},
            "definitions": {k: v for k, v in schema["definitions"].items() if k != "sources"},
        }
    declared, used = property_names(schema), keys_used(sample)

    assert declared == used, {"unused": declared - used, "unknown": used - declared}


@pytest.mark.parametrize("name", SAMPLES)
def test_sample_is_schema_valid(name):
    Draft7Validator.check_schema(load_schema(name))

    assert Draft7Validator(load_schema(name)).is_valid(SAMPLES[name])


def test_region_map_sample_passes_semantic_validation():
    assert region_map_index_errors(SAMPLES["region_map"]) == []


def _valid(regions: list[dict]) -> bool:
    return Draft7Validator(load_schema("region_map")).is_valid({**SAMPLES["region_map"], "regions": regions})


@pytest.mark.parametrize(
    "region",
    [
        _region(startYear="1900"),
        _region(startYear=None, endYear=None, members=[_member("Q142", None, None)]),
        {key: value for key, value in _region().items() if key != "startYear"},
        _region(members=[]),
        _region(members=[{**_member("Q142"), "extra": 1}]),
        _region(members=[{key: value for key, value in _member("Q142").items() if key != "name"}]),
        _region(kind="province"),
        _region("Q91", kind="zone", startYear=1900),
        _region("Q90", kind="city", startYear="1900"),
        _region(unknown=1),
    ],
    ids=[
        "string-year",
        "null-years-are-schema-valid",
        "country-without-startYear",
        "empty-members",
        "member-unknown-key",
        "member-missing-name",
        "unknown-kind",
        "zone-with-date",
        "city-string-year",
        "unknown-key",
    ],
)
def test_schema_rejects_malformed_regions(region):
    accepted = region["id"] == "Q142" and region.get("startYear", 0) is None
    assert _valid([region]) is accepted


def _dated_region(region_id: str, **overrides) -> dict:
    region = _region(region_id, **overrides)
    del region["kind"], region["parentId"], region["childIds"], region["zoneIds"]
    region.pop("cityIds", None)
    region.pop("periodIds", None)
    region.setdefault("drawingId", f"drawing-{region_id}")
    return region


def test_dated_graph_has_no_intrinsic_kind():
    # X's political parent changes at 1713: A until it, B from it, both regions keep their own lifespans.
    graph = {
        "schemaVersion": 2,
        "buildYear": 2026,
        "minYear": 1600,
        "maxYear": 2000,
        "tileset": "0" * 64,
        "genreHomes": {},
        "regions": [
            _dated_region("Q142", startYear=1600, endYear=None, members=None, parents=[]),
            _dated_region("Q143", startYear=1600, endYear=None, members=None, parents=[]),
            _dated_region(
                "Q100",
                startYear=1600,
                endYear=None,
                members=None,
                parents=[
                    {"id": "Q142", "relation": "political", "startYear": None, "endYear": 1713},
                    {"id": "Q143", "relation": "political", "startYear": 1713, "endYear": None},
                ],
            ),
        ],
    }

    assert first_error("region_map_graph", graph) is None
    assert all("kind" not in region for region in graph["regions"])


@pytest.mark.parametrize("legacy", [{"kind": "country"}, {"parentId": None}, {"childIds": []}, {"zoneIds": []}])
def test_dated_graph_rejects_legacy_hierarchy_fields(legacy):
    graph = {
        "schemaVersion": 2,
        "buildYear": 2026,
        "minYear": 1600,
        "maxYear": 2000,
        "tileset": "0" * 64,
        "genreHomes": {},
        "regions": [_dated_region("Q142", startYear=1600, endYear=None, members=None, parents=[]) | legacy],
    }

    assert first_error("region_map_graph", graph) is not None
