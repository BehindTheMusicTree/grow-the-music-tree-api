"""Place graph of a region map document, read the way the-music-tree-geography's `PlaceGraph` expects it.

Version 1 (`region_map_index`, no `schemaVersion`) and version 2 (`region_map_graph`, `schemaVersion: 2`) are both read
until the version 1 reader is dropped (#875). Version 1 edges are the map's navigation, inverted: `childIds` and `cityIds`
of a region name its immediate children. `parentId` and `zoneIds` are not edges: `zoneIds` lists every zone above a
place, not its immediate parents. Edges to dated former places and a city's further parents are not in the index.
"""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .region_map_graph import WORLD

TRADITION_RELATION = "tradition"
SUPPORTED_VERSIONS = (2,)

Span = tuple[int | None, int | None]
Edge = tuple[str, str, int | None, int | None]


@dataclass(frozen=True)
class PlaceGraphParts:
    spans: dict[str, Span]
    edges: tuple[Edge, ...]
    """(child, parent, start, end) with the edge's own span, open when the document gives none."""
    overviews: dict[str, str]
    """Place -> overviewItemId, only the places that have one."""
    listed_genres: dict[str, frozenset[str]]
    """Item id -> places listing it with a relation other than `tradition`."""


def place_graph_parts(index: Mapping[str, Any]) -> PlaceGraphParts:
    version = index.get("schemaVersion")
    if version is None:
        return _from_version_1(index)
    if version not in SUPPORTED_VERSIONS:
        raise ValueError(f"unsupported region map schemaVersion {version!r}; expected one of {SUPPORTED_VERSIONS}")
    return _from_version_2(index)


def _from_version_1(index: Mapping[str, Any]) -> PlaceGraphParts:
    regions = index["regions"]
    edges: dict[Edge, None] = {}
    for region in regions:
        region_id = region["id"]
        for child_id in region["childIds"]:
            edges[(child_id, region_id, None, None)] = None
        for city_id in region.get("cityIds", []):
            edges[(city_id, region_id, None, None)] = None
    return _parts(regions, tuple(edges))


def _from_version_2(index: Mapping[str, Any]) -> PlaceGraphParts:
    regions = index["regions"]
    edges: dict[Edge, None] = {}
    for region in regions:
        for parent in region["parents"]:
            if parent["id"] != WORLD:
                edges[(region["id"], parent["id"], parent.get("startYear"), parent.get("endYear"))] = None
    return _parts(regions, tuple(edges))


def _parts(regions: list[dict[str, Any]], edges: tuple[Edge, ...]) -> PlaceGraphParts:
    spans: dict[str, Span] = {}
    overviews: dict[str, str] = {}
    listed: dict[str, set[str]] = defaultdict(set)
    for region in regions:
        region_id = region["id"]
        spans[region_id] = (region.get("startYear"), region.get("endYear"))
        if region["overviewItemId"] is not None:
            overviews[region_id] = region["overviewItemId"]
        for genre in region["genres"]:
            if genre["relation"] != TRADITION_RELATION:
                listed[genre["itemId"]].add(region_id)
    return PlaceGraphParts(
        spans=spans,
        edges=edges,
        overviews=overviews,
        listed_genres={item_id: frozenset(places) for item_id, places in listed.items()},
    )
