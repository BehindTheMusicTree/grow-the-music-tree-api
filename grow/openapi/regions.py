from typing import Any

from django.urls import reverse

from grow.curation.place_ids import PLACE_ID_MAX_LENGTH, PlaceStatus
from grow.openapi.documents import component_ref, object_schema
from grow.region_map.bulk_import.merge import OPTIONAL_SCHEMA_NAMES, SCHEMA_NAMES_BY_VERSION

_STRING = {"type": "string"}
_HEADER = {"schema": _STRING}
_ETAG = {"ETag": {"schema": _STRING, "required": True}}
_IF_NONE_MATCH = {"name": "If-None-Match", "in": "header", **_HEADER}


def legacy_region_map() -> dict[str, Any]:
    # Old indexes were checked before storage, then served byte for byte even after the format changed.
    genre = object_schema({"itemId": _STRING}, closed=False)
    region = object_schema({"genres": {"type": "array", "items": genre}}, closed=False)
    hidden_region = object_schema({"id": _STRING}, closed=False)
    for schema in (genre, region, hidden_region):
        schema["additionalProperties"] = True
    return {
        "type": "object",
        "additionalProperties": True,
        "description": "Index archived before the current region map contract. Hidden regions may be inline.",
        "required": ["tileset", "regions"],
        "not": {"required": ["files"]},
        "properties": {
            "tileset": {"type": "string", "pattern": "^[0-9a-f]{64}$", "maxLength": 64},
            "regions": {"type": "array", "items": region},
            "hiddenRegions": {"type": "array", "items": hidden_region},
            # A versioned document is never archived, so a malformed version 2 cannot pass as one.
            "schemaVersion": False,
        },
    }


def _json_response(schema: dict[str, Any], description: str, **kwargs: Any) -> dict[str, Any]:
    return {"description": description, "content": {"application/json": {"schema": schema}}, **kwargs}


def region_map_paths() -> dict[str, Any]:
    missing = _json_response(object_schema({"detail": _STRING}), "No region map snapshot or file is available.")
    lexicon_row = object_schema(
        {
            "itemId": {**_STRING, "description": "Genre item ID used by the region map index."},
            "uuid": {"type": "string", "format": "uuid"},
            "name": _STRING,
            "treeName": _STRING,
            "isUmbrella": {"type": "boolean"},
            "viewsCount": {"type": "integer"},
        }
    )
    # Version 1 targets carry a kind and a hidden flag; version 2 nodes carry their own period instead.
    attachable_row = {
        "oneOf": [
            object_schema(
                {
                    "id": _STRING,
                    "name": _STRING,
                    "kind": _STRING,
                    "hidden": {"type": "boolean"},
                }
            ),
            object_schema(
                {
                    "id": _STRING,
                    "name": _STRING,
                    "startYear": {"type": ["integer", "null"]},
                    "endYear": {"type": ["integer", "null"]},
                }
            ),
        ]
    }
    resolution = object_schema(
        {
            "id": _STRING,
            "status": {
                "type": "string",
                "enum": [status.value for status in PlaceStatus if status != PlaceStatus.UNKNOWN],
            },
            "placeId": {"type": ["string", "null"]},
        }
    )
    # The ordinary Django views do not appear in DRF's endpoint enumeration.
    return {
        reverse("region-map-index"): {
            "get": {
                "operationId": "region_map_index",
                "tags": ["regions"],
                "security": [],
                "parameters": [_IF_NONE_MATCH, {"name": "Accept-Encoding", "in": "header", **_HEADER}],
                "responses": {
                    "200": _json_response(
                        {
                            "anyOf": [
                                component_ref("RegionMapGraph"),
                                component_ref("RegionMap"),
                                component_ref("LegacyRegionMap"),
                            ]
                        },
                        "Latest region map. The ETag is specific to the encoding.",
                        headers={**_ETAG, "Content-Encoding": {"schema": {"const": "gzip"}}},
                    ),
                    "304": {"description": "The matching representation is unchanged.", "headers": _ETAG},
                    "404": missing,
                },
            }
        },
        reverse("region-map-genres"): {
            "get": {
                "operationId": "region_map_genres",
                "tags": ["regions"],
                "security": [],
                "parameters": [_IF_NONE_MATCH],
                "responses": {
                    "200": _json_response(
                        {"type": "array", "items": lexicon_row}, "Genres referenced by the latest map.", headers=_ETAG
                    ),
                    "304": {"description": "The genre lexicon is unchanged.", "headers": _ETAG},
                    "404": missing,
                },
            }
        },
        reverse("region-map-attachable"): {
            "get": {
                "operationId": "region_map_attachable",
                "tags": ["regions"],
                "security": [],
                "responses": {
                    "200": _json_response(
                        {"type": "array", "items": attachable_row},
                        "Visible and hidden targets for tradition placement, version 1 or version 2 (dated nodes).",
                    ),
                    "404": missing,
                },
            }
        },
        reverse("region-map-resolve"): {
            "get": {
                "operationId": "region_map_resolve",
                "tags": ["regions"],
                "security": [],
                "parameters": [
                    {
                        "name": "id",
                        "in": "query",
                        "required": True,
                        "schema": {**_STRING, "minLength": 1, "maxLength": PLACE_ID_MAX_LENGTH},
                        "description": "A place ID, possibly redirected or retired since.",
                    }
                ],
                "responses": {
                    "200": _json_response(
                        resolution,
                        "`placeId` is the current ID: `id` itself when `current`, null when `retired`.",
                    ),
                    "400": _json_response(object_schema({"detail": _STRING}), "`id` is missing or too long."),
                    "404": _json_response(object_schema({"detail": _STRING}), "Unknown place."),
                },
            }
        },
    }


def region_map_import_row(component_names: dict[str, str]) -> dict[str, Any]:
    # `index.json` has one schema per version, so a path can match two branches: `anyOf`, not `oneOf`.
    file_sets = [*SCHEMA_NAMES_BY_VERSION.values(), OPTIONAL_SCHEMA_NAMES]
    pairs = sorted({(path, name) for schemas in file_sets for path, name in schemas.items()})
    return {
        "anyOf": [
            object_schema(
                {
                    "path": {"const": path},
                    "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                    "document": component_ref(component_names[name]),
                },
                closed=False,
            )
            for path, name in pairs
        ]
    }
