"""Resolves a place ID, possibly old, to the current one. Curated rows are stored as written and resolved on read.

A node of the region map is current: while the map still has it, the pipeline still knows it. Otherwise the published
redirects and the map's accepted identifiers are followed.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from grow.curation.place_graph import load_place_graph
from grow.model.region_map.RegionMapPlace import RegionMapPlace
from grow.reference.models import PlaceRedirect

KEY_SEPARATOR = "\t"
PLACE_ID_MAX_LENGTH = 255
# The curation lists whose `place_id` is resolved. The lists defining the places themselves are not: the pipeline builds
# the places from them.
PLACE_LISTS = ("place_anchorings", "genre_origins", "song_origins", "combined_genre_targets", "identity_places")


class PlaceStatus(StrEnum):
    CURRENT = "current"
    REDIRECTED = "redirected"
    RETIRED = "retired"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class PlaceResolution:
    status: PlaceStatus
    place_id: str | None
    reason: str | None = None

    def effective(self, stored: str) -> str:
        """The ID a row naming `stored` stands for: an unresolved one stands for itself."""
        return self.place_id or stored


def resolve_places(ids: Iterable[str]) -> dict[str, PlaceResolution]:
    """The resolution of each ID, in a number of queries bounded by the longest chain."""
    ids = set(ids)
    if not ids:
        return {}
    loaded = load_place_graph()
    graph = loaded.graph if loaded is not None else ()
    resolved: dict[str, PlaceResolution] = {}
    # start -> (ID reached so far, IDs already visited)
    pending = {start: (start, {start}) for start in ids}
    while pending:
        frontier = {current for current, _ in pending.values() if current not in graph}
        redirects = {
            old_id: (target, reason)
            for old_id, target, reason in PlaceRedirect.objects.filter(old_id__in=frontier).values_list(
                "old_id", "place_id", "reason"
            )
        }
        aliases = dict(RegionMapPlace.objects.filter(identifier__in=frontier).values_list("identifier", "place_id"))
        following = {}
        for start, (current, seen) in pending.items():
            arrived = PlaceStatus.CURRENT if current == start else PlaceStatus.REDIRECTED
            if current in graph:
                resolved[start] = PlaceResolution(arrived, current)
                continue
            if current in redirects:
                target, reason = redirects[current]
                if target is None:
                    resolved[start] = PlaceResolution(PlaceStatus.RETIRED, None, reason)
                    continue
            elif aliases.get(current) == current:
                resolved[start] = PlaceResolution(arrived, current)
                continue
            elif current in aliases:
                target = aliases[current]
            else:
                # A redirect or an alias leading to a place neither the map nor the accepted list has yet.
                resolved[start] = (
                    PlaceResolution(PlaceStatus.UNKNOWN, None)
                    if current == start
                    else PlaceResolution(PlaceStatus.REDIRECTED, current)
                )
                continue
            if target in seen:
                resolved[start] = PlaceResolution(PlaceStatus.UNKNOWN, None)
                continue
            following[start] = (target, seen | {target})
        pending = following
    return resolved


def unresolved_error(place_id: str, resolution: PlaceResolution) -> str:
    if resolution.status == PlaceStatus.RETIRED:
        return f"Place {place_id} is retired: {resolution.reason}"
    return f"Unknown place {place_id}"


def place_of(key: str) -> str:
    """The place ID of a key of the lists keyed `(owner, place_id)`."""
    return key.split(KEY_SEPARATOR)[1]


def winners(places: dict[str, str], resolved: dict[str, PlaceResolution]) -> dict[str, str]:
    """Of the rows of one owner (stored key -> stored place ID), the winning key of each place: the row written with
    the current ID, else the smallest stored key."""
    chosen: dict[str, tuple[bool, str]] = {}
    for key, stored in places.items():
        effective = resolved[stored].effective(stored)
        rank = (stored != effective, key)
        if effective not in chosen or rank < chosen[effective]:
            chosen[effective] = rank
    return {effective: key for effective, (_, key) in chosen.items()}


def find_duplicate_place(others: Iterable[str], place_id: str) -> str | None:
    """The key among `others` (keys of one owner) naming the same place as `place_id`, if any."""
    keys = list(others)
    resolved = resolve_places([place_id, *map(place_of, keys)])
    effective = resolved[place_id].effective(place_id)
    return next((key for key in keys if resolved[place_of(key)].effective(place_of(key)) == effective), None)
