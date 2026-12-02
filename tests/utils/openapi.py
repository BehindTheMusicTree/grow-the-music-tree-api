import copy
import gzip
import json
import re
from functools import cache
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry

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
    """Replace random uuids (numbered by first appearance) and timestamps so a response can be a committed fixture."""
    seen = {}

    def number(match):
        index = seen.setdefault(match.group(0), len(seen) + 1)
        return f"00000000-0000-4000-8000-{index:012d}"

    def walk(node):
        if isinstance(node, dict):
            return {key: walk(value) for key, value in node.items()}
        if isinstance(node, list):
            return [walk(value) for value in node]
        if isinstance(node, str):
            return UUID_PATTERN.sub(number, TIMESTAMP_PATTERN.sub("2026-01-02T03:04:05.000000+00:00", node))
        return node

    return walk(data)
