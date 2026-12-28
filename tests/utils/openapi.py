import copy
import gzip
import json
import re
from functools import cache
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry

from grow.genre_graph.tmt_ids import TMT_ID_PATTERN

ROOT = Path(__file__).resolve().parents[2]


def wire_fixture(name):
    return json.loads((ROOT / "tests/fixtures/openapi" / f"{name}.json").read_text(encoding="utf-8"))


@cache
def committed_schema():
    return yaml.safe_load((ROOT / "openapi.yaml").read_text(encoding="utf-8"))


def wire_validator(document, fragment):
    return Draft202012Validator(
        {**document, "allOf": [fragment]}, registry=Registry(), format_checker=Draft202012Validator.FORMAT_CHECKER
    )


# Embedded Gold contracts (embed_wire_contracts): their optionality belongs to the pipeline contract.
EMBEDDED_CONTRACT_PREFIXES = (
    "GenreGraph_",
    "LegacyGenreGraph_",
    "RegionMap_",
    "RegionMapGraph_",
    "LegacyRegionMap",
    "ReferenceChangeset_",
    "ReferenceEdition_",
)

# Response properties that are really omitted from some responses, by component: dict-built responses whose keys
# depend on the data. Every other readable property is always emitted, hence required.
CONDITIONAL_RESPONSE_FIELDS: dict[str, frozenset[str]] = {
    "CatalogueImportRunStatus": frozenset({"error", "progress", "result"}),
    "CatalogueMergeResult": frozenset({"stepTimings"}),
    "CurationColumnSpec": frozenset({"choices"}),
    "GenreCountsByScope": frozenset({"global", "regional"}),
    "GenreGraphImportRunStatus": frozenset({"error", "progress", "result"}),
    "HealthCheckEntry": frozenset({"message", "vendor"}),
    "ImportSqlActivity": frozenset({"blockerCount", "queryAgeSeconds", "sessionPresent", "state", "waitEventType"}),
    "PipelineRun": frozenset({"manifestSha256", "songsSnapshotSha256", "sourceRunUuid"}),
    "PipelineRunHistory": frozenset({"manifestSha256", "songsSnapshotSha256", "sourceRunUuid"}),
    "PipelineRunLatest": frozenset({"manifestSha256", "songsSnapshotSha256", "sourceRunUuid"}),
    "ReferenceError": frozenset({"conflicts", "message", "problems"}),
    "RegionMapGraph": frozenset({"historicalAttribution", "historicalTileset"}),
    "RegionMapImportRunStatus": frozenset({"error", "progress", "result"}),
}


def is_embedded_contract(name: str) -> bool:
    return name.startswith(EMBEDDED_CONTRACT_PREFIXES)


def optional_response_properties(document: dict) -> dict[str, frozenset[str]]:
    """Properties missing from `required`, by schema reachable from a response (components, else the operation)."""
    components = document["components"]["schemas"]
    seen: set[str] = set()
    gaps: dict[str, set[str]] = {}

    def walk(node, where):
        if isinstance(node, dict):
            ref = node.get("$ref", "")
            if ref.startswith("#/components/schemas/"):
                name = ref.rsplit("/", 1)[1]
                if name not in seen:
                    seen.add(name)
                    walk(components[name], name)
                return
            if "properties" in node:
                missing = set(node["properties"]) - set(node.get("required", []))
                if missing:
                    gaps.setdefault(where, set()).update(missing)
            for value in node.values():
                walk(value, where)
        elif isinstance(node, list):
            for value in node:
                walk(value, where)

    for path, operations in document["paths"].items():
        for method, operation in operations.items():
            if isinstance(operation, dict):
                for code, response in operation.get("responses", {}).items():
                    walk(response, f"{method.upper()} {path} {code}")
    return {name: frozenset(props) for name, props in gaps.items() if not is_embedded_contract(name)}


# Served but hidden from the schema until clients drop it (#885): the strict check accepts it as an optional key. Step C removes the field and this entry.
UNDECLARED_RESPONSE_FIELDS: dict[str, frozenset[str]] = {"GenreSimple": frozenset({"hasNameConflict"})}


@cache
def strict_schema():
    # Every object schema that lists properties rejects undeclared keys. All allOf in the document wrap a single
    # member, so unevaluatedProperties cannot clash with sibling schemas.
    document = copy.deepcopy(committed_schema())

    def forbid_extra(node):
        if isinstance(node, dict):
            if "properties" in node and "additionalProperties" not in node:
                node["unevaluatedProperties"] = False
            for value in node.values():
                forbid_extra(value)
        elif isinstance(node, list):
            for value in node:
                forbid_extra(value)

    forbid_extra(document)
    for name, component in document["components"]["schemas"].items():
        if "properties" in component and not is_embedded_contract(name):
            hidden = UNDECLARED_RESPONSE_FIELDS.get(name, frozenset())
            for field in hidden:
                component["properties"][field] = {}
            optional = CONDITIONAL_RESPONSE_FIELDS.get(name, frozenset()) | hidden
            component["required"] = [prop for prop in component["properties"] if prop not in optional]
    return document


def schema_path(url, paths):
    if url in paths:
        return url
    for template in paths:
        if re.fullmatch(re.sub(r"\{[^}/]+\}", "[^/]+", template), url):
            return template
    raise KeyError(url)


def assert_response_matches_schema(response, path, method="get", *, strict=False):
    schema = strict_schema() if strict else committed_schema()
    definition = schema["paths"][schema_path(path, schema["paths"])][method]["responses"][str(response.status_code)]
    if "content" not in definition:
        assert not response.content
        return None
    media = response.headers["Content-Type"].split(";", 1)[0]
    data = (
        json.loads(gzip.decompress(response.content))
        if response.headers.get("Content-Encoding") == "gzip"
        else response.json()
    )
    wire_validator(schema, definition["content"][media]["schema"]).validate(data)
    return data


UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TIMESTAMP_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+[+-]\d{2}:\d{2}")


def normalize_wire(data):
    """Replace random uuids and the tmt ids minted from them (numbered by first appearance) and timestamps so a
    response can be a committed fixture."""
    seen = {}
    tmt_seen = {}

    def number(match):
        index = seen.setdefault(match.group(0), len(seen) + 1)
        return f"00000000-0000-4000-8000-{index:012d}"

    def number_tmt_id(match):
        index = tmt_seen.setdefault(match.group(0), len(tmt_seen) + 1)
        return f"tmtg_{index:010d}"

    def walk(node):
        if isinstance(node, dict):
            return {key: walk(value) for key, value in node.items()}
        if isinstance(node, list):
            return [walk(value) for value in node]
        if isinstance(node, str):
            text = TMT_ID_PATTERN.sub(number_tmt_id, node)
            return UUID_PATTERN.sub(number, TIMESTAMP_PATTERN.sub("2026-01-02T03:04:05.000000+00:00", text))
        return node

    return walk(data)
