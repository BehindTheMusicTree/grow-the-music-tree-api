"""Contracts of the documents exchanged with grow, which owns them: it validates the imports and produces the export."""

import json
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft7Validator, Draft202012Validator
from jsonschema.protocols import Validator

from .place_graph import place_graph_parts as place_graph_parts
from .place_reference import PLACE_REFERENCE_CREDITS as PLACE_REFERENCE_CREDITS
from .place_reference import PlaceProblem as PlaceProblem
from .place_reference import place_problems as place_problems
from .place_reference import place_reference_errors as place_reference_errors
from .places import places_errors as places_errors
from .reference_edition import canonical_bytes as canonical_bytes
from .reference_edition import digest as digest
from .reference_edition import reference_edition_errors as reference_edition_errors
from .region_map_graph import parent_coverage_gaps as parent_coverage_gaps
from .region_map_graph import region_map_graph_errors as region_map_graph_errors
from .region_map_index import region_map_index_errors as region_map_index_errors
from .region_outlines import OUTLINE_STATES as OUTLINE_STATES
from .region_outlines import drawing_fingerprints as drawing_fingerprints
from .region_outlines import region_outlines_errors as region_outlines_errors
from .source_differences import source_differences_errors as source_differences_errors

SCHEMAS_DIR = Path(__file__).parent / "schemas"
SCHEMA_NAMES = (
    "artist",
    "genealogy",
    "region_map",
    "region_map_graph",
    "hidden_regions",
    "synthesized_overview_alerts",
    "places",
    "curation_resolutions",
    "curation_export",
    "source_differences",
    "changeset",
    "reference_edition",
    "place_reference",
    "region_outlines",
)


def load_schema(name: str) -> dict[str, Any]:
    if name not in SCHEMA_NAMES:
        raise ValueError(f"unknown schema {name!r}; expected one of {SCHEMA_NAMES}")
    return json.loads((SCHEMAS_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))


@cache
def validator(name: str) -> Validator:
    """Validator for the schema's own draft: `genealogy` and the region map ones are draft-07, the others 2020-12."""
    schema = load_schema(name)
    cls = Draft7Validator if schema["$schema"].startswith("http://json-schema.org/draft-07") else Draft202012Validator
    cls.check_schema(schema)
    return cls(schema)


def first_error(name: str, document: Any) -> str | None:
    """The most specific schema violation as `path: message`, or None when the document is valid."""
    error = next(iter(sorted(validator(name).iter_errors(document), key=lambda e: list(e.absolute_path))), None)
    if error is None:
        return None
    return f"{'/'.join(str(p) for p in error.absolute_path) or '<root>'}: {error.message}"
