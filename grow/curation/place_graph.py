"""The place graph of the latest region map, shared by the anchor preview and the place ID resolver."""

import gzip
import json
from dataclasses import dataclass, replace

from the_music_tree_geography.place_anchoring import PlaceEdge, PlaceGraph, TimeSpan
from the_music_tree_grow_contracts import place_graph_parts

from grow.curation.rule_set import merged_overviews
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.region_map.RegionMapFile import RegionMapFile
from grow.model.region_map.RegionMapSnapshot import RegionMapSnapshot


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
