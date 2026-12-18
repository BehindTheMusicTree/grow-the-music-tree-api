"""Gold region map export (index, synthesized overview alerts): grow validates each file against its own JSON Schema at
import time.

The samples are the integration test's documents: the version 2 index is schema-valid and carries every property of its
schema, and the alerts file is the integration test's alerts document.
"""

import pytest
from jsonschema import Draft7Validator
from the_music_tree_grow_contracts import first_error, load_schema, region_map_graph_errors

from tests.integration.region_map.test_region_map import ALERT, _index, _region
from tests.utils.json_schema import keys_used, property_names

# The schema still declares the optional lineage fields: one region carries them so the sample covers every property.
FULL_REGION = _region(
    "Q142",
    isoCode="FR",
    mainBbox=[0, 0, 1, 1],
    periodIds=["Q93"],
    members=[{"id": "Q142", "name": "Q142", "startYear": 1600, "endYear": None}],
)
SAMPLES = {
    "region_map_graph": _index([FULL_REGION]),
    "synthesized_overview_alerts": {"alerts": [ALERT]},
}


@pytest.mark.parametrize("name", SAMPLES)
def test_sample_covers_every_schema_property(name):
    # `genreHomes` is keyed by genre id: its keys are data, not properties.
    sample = {key: {} if key == "genreHomes" else value for key, value in SAMPLES[name].items()}
    declared, used = property_names(load_schema(name)), keys_used(sample)

    assert declared == used, {"unused": declared - used, "unknown": used - declared}


@pytest.mark.parametrize("name", SAMPLES)
def test_sample_is_schema_valid(name):
    Draft7Validator.check_schema(load_schema(name))

    assert Draft7Validator(load_schema(name)).is_valid(SAMPLES[name])


def test_region_map_sample_passes_semantic_validation():
    assert region_map_graph_errors(SAMPLES["region_map_graph"]) == []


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
            _region("Q142", startYear=1600, endYear=None, parents=[]),
            _region("Q143", startYear=1600, endYear=None, parents=[]),
            _region(
                "Q100",
                startYear=1600,
                endYear=None,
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
        "regions": [_region("Q142", startYear=1600, endYear=None, parents=[]) | legacy],
    }

    assert first_error("region_map_graph", graph) is not None
