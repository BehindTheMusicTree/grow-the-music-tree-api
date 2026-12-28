"""Place anchorings: a curated genre anchor on a region map node, resolved to overviews by the shared geography function.

Gold resolves the same anchors (pipelines#972). Grow previews that resolution and reports the anchors the latest region
map makes redundant or unknown.
"""

import gzip
import json
from dataclasses import dataclass, replace
from typing import Any

from the_music_tree_geography.place_anchoring import (
    AnchorResolution,
    PlaceEdge,
    PlaceGraph,
    TimeSpan,
    resolve_place_anchors,
)
from the_music_tree_grow_contracts import place_graph_parts

from grow.curation.rule_set import merged_overviews
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.region_map.RegionMapFile import RegionMapFile
from grow.model.region_map.RegionMapSnapshot import RegionMapSnapshot

LIST_NAME = "place_anchorings"
KEY_SEPARATOR = "\t"


@dataclass(frozen=True)
class LoadedPlaceGraph:
    checksum: str
    graph: PlaceGraph
    spans: dict[str, TimeSpan]
    overviews: dict[str, str]
    listed_genres: dict[str, frozenset[str]]


_memo: LoadedPlaceGraph | None = None


def _indexed_place_graph() -> LoadedPlaceGraph | None:
    """The place graph as the index publishes it. Memoised on the index checksum."""
    global _memo
    snapshot = RegionMapSnapshot.objects.first()
    if snapshot is None:
        return None
    if _memo is not None and _memo.checksum == snapshot.checksum:
        return _memo
    body = RegionMapFile.objects.filter(pk=snapshot.checksum).values_list("body", flat=True).first()
    if body is None:
        raise RuntimeError(f"region map index {snapshot.checksum} has a snapshot but no stored file")
    parts = place_graph_parts(json.loads(gzip.decompress(bytes(body))))
    spans = {place: TimeSpan(start, end) for place, (start, end) in parts.spans.items()}
    graph = PlaceGraph(
        spans=spans,
        edges=[PlaceEdge(child, parent, TimeSpan(start, end)) for child, parent, start, end in parts.edges],
    )
    _memo = LoadedPlaceGraph(
        checksum=snapshot.checksum,
        graph=graph,
        spans=spans,
        overviews=parts.overviews,
        listed_genres=dict(parts.listed_genres),
    )
    return _memo


def load_place_graph() -> LoadedPlaceGraph | None:
    """The place graph of the latest region map, or None without a snapshot. A merged overview is named by its
    target."""
    loaded = _indexed_place_graph()
    if loaded is None:
        return None
    # Applied after the memo, which is keyed on the index alone: a merge doesn't change the index.
    merged = merged_overviews(CurationEntry.objects.all())
    return replace(loaded, overviews={place: merged.get(item, item) for place, item in loaded.overviews.items()})


def curated_places(item_id: str) -> set[str]:
    keys = CurationEntry.objects.filter(list_name=LIST_NAME, key__startswith=f"{item_id}{KEY_SEPARATOR}")
    return {key.split(KEY_SEPARATOR)[1] for key in keys.values_list("key", flat=True)}


def _resolve(loaded: LoadedPlaceGraph, item_id: str, curated: set[str]) -> AnchorResolution:
    # Automatic places (the places listing the genre in the region map) are always in the graph.
    anchors = curated | set(loaded.listed_genres.get(item_id, ()))
    return resolve_place_anchors(loaded.graph, loaded.overviews, anchors)


def item_resolution_payload(loaded: LoadedPlaceGraph, item_id: str, *, add: str | None = None) -> dict[str, Any]:
    """The payload of `item_id`'s resolution, with `add` (a known place about to be written) counted as curated."""
    curated = curated_places(item_id)
    if add is not None:
        curated.add(add)
    known = {place for place in curated if place in loaded.graph}
    return resolution_payload(_resolve(loaded, item_id, known), known)


def resolution_payload(resolution: AnchorResolution, curated: set[str]) -> dict[str, Any]:
    return {
        "targets": [
            {
                "placeId": target.place_id,
                "overviewId": target.overview_id,
                "generated": target.overview_id is None,
                "curated": target.place_id in curated,
            }
            for target in resolution.kept
        ],
        "redundant": [
            {
                "placeId": redundant.place_id,
                "keptPlaceIds": list(redundant.kept_place_ids),
                "curated": redundant.place_id in curated,
            }
            for redundant in resolution.redundant
        ],
    }


def report_place_anchors(loaded: LoadedPlaceGraph | None) -> None:
    """Replaces the place anchor alerts: redundant curated anchors and curated places the map no longer has.

    Automatic places made redundant by a curated one are the expected refinement, not reported.
    """
    CurationReviewItem.objects.filter(reason__in=CurationReviewItem.PLACE_ANCHOR_REASONS).delete()
    if loaded is None:
        return
    keys = CurationEntry.objects.filter(list_name=LIST_NAME).values_list("key", flat=True)
    item_ids = sorted({key.split(KEY_SEPARATOR)[0] for key in keys})
    alerts: list[CurationReviewItem] = []
    for item_id in item_ids:
        curated = curated_places(item_id)
        known = {place for place in curated if place in loaded.graph}
        for place in sorted(curated - known):
            alerts.append(_alert(item_id, place, CurationReviewItem.Reason.UNKNOWN_PLACE_ANCHOR, {"placeId": place}))
        for redundant in _resolve(loaded, item_id, known).redundant:
            if redundant.place_id in known:
                evidence = {
                    "placeId": redundant.place_id,
                    "keptPlaceIds": list(redundant.kept_place_ids),
                    "curated": True,
                }
                alerts.append(
                    _alert(item_id, redundant.place_id, CurationReviewItem.Reason.REDUNDANT_PLACE_ANCHOR, evidence)
                )
    CurationReviewItem.objects.bulk_create(alerts)


def _alert(item_id: str, place: str, reason: str, evidence: dict[str, Any]) -> CurationReviewItem:
    return CurationReviewItem(
        list_name=LIST_NAME,
        key=f"{item_id}{KEY_SEPARATOR}{place}",
        column="item_id",
        item_id=item_id,
        reason=reason,
        evidence=evidence,
    )
