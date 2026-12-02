from typing import Any

from the_music_tree_api_kit.view.viewset.model.AppModelViewSet import AppModelViewSet

from grow.openapi.documents import DOCUMENTS, GROW_DOCUMENTS, adapt_document
from grow.openapi.ndjson import artist_upload_row
from grow.openapi.regions import legacy_region_map, region_map_import_row, region_map_paths
from grow.openapi.trees import tree_import_components


def _is_inherited(view_cls: type, name: str) -> bool:
    inherited = getattr(AppModelViewSet, name, None)
    return inherited is not None and getattr(view_cls, name, None) is inherited


def _is_unimplemented(view_cls: type, action: str) -> bool:
    if action == "partial_update":
        # The inherited partial_update delegates to update; a view may also implement partial_update alone.
        return _is_inherited(view_cls, "partial_update") and _is_inherited(view_cls, "update")
    return _is_inherited(view_cls, action)


def drop_unimplemented_actions(endpoints: list[tuple[Any, ...]], **kwargs: Any) -> list[tuple[Any, ...]]:
    """
    Removes the operations AppModelViewSet routes but answers with 405 (the kit's ModelViewSet defaults), so the
    schema lists only what a resource implements.
    """
    kept = []
    for endpoint in endpoints:
        _path, _path_regex, method, callback = endpoint
        view_cls = getattr(callback, "cls", None)
        action = getattr(callback, "actions", {}).get(method.lower())
        if view_cls is not None and issubclass(view_cls, AppModelViewSet) and action is not None:
            if _is_unimplemented(view_cls, action):
                continue
        kept.append(endpoint)
    return kept


def _add_unique(target: dict, entries: dict) -> None:
    if overlap := target.keys() & entries.keys():
        raise ValueError(f"OpenAPI name collision: {sorted(overlap)}")
    target.update(entries)


def embed_wire_contracts(result: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    # The kit's paginator still produces nullable links in OpenAPI 3.0 form.
    def update_pagination(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("nullable") is True and node.get("type") == "string" and node.get("format") == "uri":
                node.pop("nullable")
                node["type"] = ["string", "null"]
            for value in node.values():
                update_pagination(value)
        elif isinstance(node, list):
            for value in node:
                update_pagination(value)

    update_pagination(result)
    components = result.setdefault("components", {}).setdefault("schemas", {})
    for name, load in DOCUMENTS.items():
        _add_unique(components, adapt_document(name, load()))

    _add_unique(components, tree_import_components(components))
    _add_unique(
        components,
        {
            "ArtistUploadRow": artist_upload_row(components["ArtistImportRow"]),
            "LegacyRegionMap": legacy_region_map(),
            "RegionMapImportRow": region_map_import_row(GROW_DOCUMENTS),
        },
    )
    _add_unique(result["paths"], region_map_paths())
    for path in result["paths"].values():
        for operation in path.values():
            if not isinstance(operation, dict):
                continue
            if operation.pop("x-grow-required-body", False):
                operation["requestBody"]["required"] = True
            if "x-ndjson-item-schema" in operation:
                media = operation["requestBody"]["content"]["application/x-ndjson"]
                _add_unique(media, {"x-ndjson-item-schema": operation.pop("x-ndjson-item-schema")})
    return result


def _is_nullable(schema: dict) -> bool:
    type_ = schema.get("type")
    return schema.get("nullable") is True or (isinstance(type_, list) and "null" in type_)


def declare_nullable_enums(result: dict, generator: Any, request: Any, public: bool) -> dict:
    """
    Runs before `postprocess_schema_enums`, which strips `null` from a nullable enum property unless the enum lists
    `None`: with it, the stock hook emits `oneOf: [<Enum>, NullEnum]` instead of a non-nullable reference.
    """
    for schema in result.get("components", {}).get("schemas", {}).values():
        for prop in schema.get("properties", {}).values():
            target = prop.get("items") if prop.get("type") == "array" else prop
            if isinstance(target, dict) and "enum" in target and _is_nullable(target) and None not in target["enum"]:
                target["enum"] = [*target["enum"], None]
    return result
