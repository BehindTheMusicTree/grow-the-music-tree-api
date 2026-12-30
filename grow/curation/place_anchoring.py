"""Place anchorings: a curated genre anchor on a region map node, resolved to overviews by the shared geography function.

Gold resolves the same anchors (pipelines#972). Grow previews that resolution and reports the anchors the latest region
map makes redundant or unknown.
"""

from collections import defaultdict
from typing import Any

from the_music_tree_geography.place_anchoring import AnchorResolution, resolve_place_anchors

from grow.curation.place_graph import LoadedPlaceGraph, load_place_graph
from grow.curation.place_ids import PlaceStatus, place_of, resolve_places, winners
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationReviewItem import CurationReviewItem

LIST_NAME = "place_anchorings"
KEY_SEPARATOR = "\t"


def _stored_places(item_id: str) -> dict[str, str]:
    """Stored key -> stored place ID of the genre's curated anchors."""
    keys = CurationEntry.objects.filter(list_name=LIST_NAME, key__startswith=f"{item_id}{KEY_SEPARATOR}")
    return {key: place_of(key) for key in keys.values_list("key", flat=True)}


def curated_places(item_id: str) -> set[str]:
    """The places of the genre's curated anchors, resolved: two rows naming one place are one anchor."""
    stored = set(_stored_places(item_id).values())
    return {resolution.effective(place) for place, resolution in resolve_places(stored).items()}


def _resolve(loaded: LoadedPlaceGraph, item_id: str, curated: set[str]) -> AnchorResolution:
    # Automatic places (the places listing the genre in the region map) are always in the graph.
    anchors = curated | set(loaded.listed_genres.get(item_id, ()))
    return resolve_place_anchors(loaded.graph, loaded.overviews, anchors)


def item_resolution_payload(loaded: LoadedPlaceGraph, item_id: str, *, add: str | None = None) -> dict[str, Any]:
    """The payload of `item_id`'s resolution, with `add` (a place about to be written) counted as curated."""
    curated = curated_places(item_id)
    if add is not None:
        curated.add(resolve_places([add])[add].effective(add))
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
    by_item: dict[str, dict[str, str]] = defaultdict(dict)
    for key in keys:
        by_item[key.split(KEY_SEPARATOR)[0]][key] = place_of(key)
    resolved = resolve_places(place for places in by_item.values() for place in places.values())
    alerts: list[CurationReviewItem] = []
    for item_id, places in sorted(by_item.items()):
        rows = winners(places, resolved)
        known = {place for place in rows if place in loaded.graph}
        for place in sorted(set(rows) - known):
            stored = places[rows[place]]
            status = PlaceStatus.RETIRED if resolved[stored].status == PlaceStatus.RETIRED else PlaceStatus.UNKNOWN
            evidence = {"placeId": stored, "placeStatus": status}
            alerts.append(_alert(item_id, rows[place], CurationReviewItem.Reason.UNKNOWN_PLACE_ANCHOR, evidence))
        for redundant in _resolve(loaded, item_id, known).redundant:
            if redundant.place_id in known:
                evidence = {
                    "placeId": places[rows[redundant.place_id]],
                    "keptPlaceIds": list(redundant.kept_place_ids),
                    "curated": True,
                }
                reason = CurationReviewItem.Reason.REDUNDANT_PLACE_ANCHOR
                alerts.append(_alert(item_id, rows[redundant.place_id], reason, evidence))
    CurationReviewItem.objects.bulk_create(alerts)


def _alert(item_id: str, key: str, reason: str, evidence: dict[str, Any]) -> CurationReviewItem:
    return CurationReviewItem(
        list_name=LIST_NAME,
        key=key,
        column="item_id",
        item_id=item_id,
        reason=reason,
        evidence=evidence,
    )
