"""Semantic checks of the dated region map graph: what the `region_map_graph` schema cannot express.

Intervals are `[startYear, endYear)`, null being open. Only entities carry dates: a parent link holds exactly while both
its endpoints do, so its effective interval is the intersection of the two regions' intervals (`world` is always
active). An empty effective interval is an error, and so is a selectable year in which a region exists without any
active parent.

Relations: `political` (administrative parentage) and `cultural` (area membership), for every kind. The world takes
only cultural parents, and only macro-regions and cultural regions may take it. A district has at least one city or
district among its parents, and only districts and cities may sit under a city.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from math import inf
from typing import Any

from .region_map_sources import region_map_sources_errors

WORLD = "world"
POLITICAL = "political"
CULTURAL = "cultural"
CITY = "city"
DISTRICT = "district"
URBAN_KINDS = frozenset({CITY, DISTRICT})
WORLD_KINDS = frozenset({"macro_region", "cultural_region"})

Report = Callable[[str, str, str], None]


@dataclass(frozen=True)
class _Edge:
    child: str
    field: str
    parent: str
    relation: str
    start: float
    end: float


def region_map_graph_errors(graph: dict[str, Any]) -> list[str]:
    """Collect semantic errors from a schema-valid dated graph, ordered by the ids they concern, then by field.

    A message about a region starts with `<id>.<field>: `; a document-level one has no prefix.
    """
    findings: list[tuple[tuple[str, str], str]] = []

    def report(owner: str, field: str, message: str) -> None:
        findings.append(((owner, field), f"{owner}.{field}: {message}" if owner else message))

    if graph["minYear"] > graph["maxYear"]:
        report("", "minYear", f"minYear {graph['minYear']} is after maxYear {graph['maxYear']}")
    if not graph["minYear"] <= graph["buildYear"] <= graph["maxYear"]:
        report("", "buildYear", f"buildYear {graph['buildYear']} is outside [minYear, maxYear]")
    nodes: dict[str, dict[str, Any]] = {}
    for region in graph["regions"]:
        region_id = region["id"]
        if region_id == WORLD:
            report(region_id, "id", "world is reserved for the external root")
        if region_id in nodes:
            report(region_id, "id", "is listed twice")
            continue
        nodes[region_id] = region
    _check_homes_and_overviews(graph, nodes, report)
    _check_historical(graph, report)
    for region in graph["regions"]:
        _check_drawing(region, report)
        _check_lineage(region, nodes, report)
        if _is_empty(region["startYear"], region["endYear"]):
            report(region["id"], "span", _span_message("lifespan", region["startYear"], region["endYear"]))
    edges = _check_edges(nodes, report)
    _check_coverage(graph, nodes, report)
    _check_cycles(edges, report)
    findings.sort(key=lambda finding: finding[0])
    return [message for _, message in findings] + region_map_sources_errors(graph["sources"])


def _check_homes_and_overviews(graph: dict[str, Any], nodes: dict[str, dict[str, Any]], report: Report) -> None:
    for item_id, homes in graph["genreHomes"].items():
        if missing := sorted(set(homes) - nodes.keys()):
            report(item_id, "genreHomes", f"genreHomes name unknown regions: {', '.join(missing)}")
    for region in graph["regions"]:
        overview = region["overviewItemId"]
        if overview is not None and not any(
            genre["itemId"] == overview and genre["relation"] != "tradition" for genre in region["genres"]
        ):
            report(
                region["id"], "overviewItemId", f"overviewItemId {overview!r} must be one of its non-tradition genres"
            )


def _check_historical(graph: dict[str, Any], report: Report) -> None:
    """The historical tileset comes with its credit, and outline periods need the tileset."""
    has_tileset = "historicalTileset" in graph
    if has_tileset != ("historicalAttribution" in graph):
        report("", "historicalTileset", "historicalTileset and historicalAttribution must be given together")
    for region in graph["regions"]:
        if "outlinePeriods" in region:
            if not has_tileset:
                report(region["id"], "outlinePeriods", "needs historicalTileset")
            _check_outline_periods(region, report)


def _check_outline_periods(region: dict[str, Any], report: Report) -> None:
    """Each outline period is a non-empty `[start, end)` range within the region's lifespan, after the previous one."""
    region_id = region["id"]
    first = -inf if region["startYear"] is None else region["startYear"]
    last = inf if region["endYear"] is None else region["endYear"]
    previous: tuple[int, int] | None = None
    for start, end in region["outlinePeriods"]:
        period = f"[{start}, {end})"
        if start >= end:
            report(region_id, "outlinePeriods", f"{period} is empty or reversed")
            continue
        if previous is not None and start < previous[1]:
            report(region_id, "outlinePeriods", f"{period} starts before [{previous[0]}, {previous[1]}) ends")
        if start < first or end > last:
            report(region_id, "outlinePeriods", f"{period} is outside the region's [{_year(first)}, {_year(last)})")
        previous = (start, end)


def _check_drawing(region: dict[str, Any], report: Report) -> None:
    """An undrawn region has no drawing, bbox or centroid; a drawn one has all three. Drawings may be shared."""
    drawn = region["drawingId"] is not None
    if drawn != (region["bbox"] is not None) or drawn != (region["centroid"] is not None):
        report(region["id"], "drawingId", "drawingId, bbox and centroid must be all null (undrawn) or all set")


def _check_lineage(region: dict[str, Any], nodes: dict[str, dict[str, Any]], report: Report) -> None:
    """Period references and lineage members name existing regions, with the dates of those regions, and the lineage
    ends with the region itself, in chronological order."""
    region_id = region["id"]
    for period_id in region.get("periodIds", []):
        if period_id not in nodes:
            report(region_id, "periodIds", f"period {period_id!r} is not a region")
    members = region.get("members", [])
    if len({member["id"] for member in members}) != len(members):
        report(region_id, "members", "lists a member twice")
    for member in members:
        node = nodes.get(member["id"])
        if node is None:
            report(region_id, "members", f"member {member['id']!r} is not a region")
        elif (node["startYear"], node["endYear"]) != (member["startYear"], member["endYear"]):
            report(region_id, "members", f"member {member['id']!r} dates differ from its region")
    if not members:
        return
    if members[-1]["id"] != region_id:
        report(region_id, "members", "the last member must be the region itself")
    starts = [member["startYear"] if member["startYear"] is not None else -inf for member in members]
    if starts != sorted(starts):
        report(region_id, "members", "members are not in chronological order")


def _check_edges(nodes: dict[str, dict[str, Any]], report: Report) -> list[_Edge]:
    """Every parent entry names an existing region or the world, and its effective interval is not empty.

    A link with a kind error is still reported as an edge, so that it counts for coverage and no second error follows
    from its absence.
    """
    edges: list[_Edge] = []
    for region_id, region in nodes.items():
        kind = region["kind"]
        for index, parent in enumerate(region["parents"]):
            field = f"parents[{index}]"
            parent_id, relation = parent["id"], parent["relation"]
            if parent_id == region_id:
                report(region_id, field, "must not be its own parent")
                continue
            if parent_id != WORLD and parent_id not in nodes:
                report(region_id, field, f"parent {parent_id!r} is not a region")
                continue
            if parent_id == WORLD:
                if relation != CULTURAL:
                    report(region_id, field, f"the world only takes cultural parents, got {relation}")
                elif kind not in WORLD_KINDS:
                    report(region_id, field, f"a {kind} must not be a child of world")
            elif nodes[parent_id]["kind"] == CITY and kind not in URBAN_KINDS:
                report(region_id, field, f"a {kind} must not be a child of the city {parent_id}")
            start, end = _active_interval(region, None if parent_id == WORLD else nodes[parent_id])
            if start >= end:
                report(region_id, field, f"effective interval [{_year(start)}, {_year(end)}) to {parent_id} is empty")
                continue
            edges.append(_Edge(region_id, field, parent_id, relation, start, end))
        if kind == DISTRICT and _lacks_urban_parent(region, nodes):
            report(region_id, "parents", "a district needs a city or a district among its parents")
    return edges


def _lacks_urban_parent(region: dict[str, Any], nodes: dict[str, dict[str, Any]]) -> bool:
    """Undecided, so False, while a link is broken: this error would hide the link's own one, and the importer shows only the first."""
    parent_ids = [parent["id"] for parent in region["parents"]]
    if any(parent_id == region["id"] or (parent_id != WORLD and parent_id not in nodes) for parent_id in parent_ids):
        return False
    return not any(parent_id != WORLD and nodes[parent_id]["kind"] in URBAN_KINDS for parent_id in parent_ids)


def parent_coverage_gaps(
    regions: Iterable[Mapping[str, Any]], *, min_year: int, max_year: int
) -> dict[str, list[tuple[int, int]]]:
    """The `[start, end)` year ranges of each region without an active parent, chronological, by region id.

    Only `id`, `startYear`, `endYear` and `parents[].id` are read, so it applies before a graph exists. A link holds
    while both regions exist. The selector bounds are inclusive, so coverage runs to `max_year + 1`. Self links, unknown
    parents and empty intervals cover nothing. Regions without a gap are absent; a duplicate id raises `ValueError`.
    """
    nodes: dict[str, Mapping[str, Any]] = {}
    for region in regions:
        if region["id"] in nodes:
            raise ValueError(f"region {region['id']!r} is listed twice")
        nodes[region["id"]] = region
    gaps: dict[str, list[tuple[int, int]]] = {}
    for region_id, region in nodes.items():
        cursor = min_year if region["startYear"] is None else max(region["startYear"], min_year)
        end = max_year + 1 if region["endYear"] is None else min(region["endYear"], max_year + 1)
        intervals = sorted(
            _active_interval(region, None if parent["id"] == WORLD else nodes[parent["id"]])
            for parent in region["parents"]
            if parent["id"] != region_id and (parent["id"] == WORLD or parent["id"] in nodes)
        )
        ranges: list[tuple[int, int]] = []
        for start, stop in intervals:
            if start >= stop:
                continue
            if cursor >= end or start >= end:
                break
            if start > cursor:
                ranges.append((cursor, int(start)))
            cursor = int(min(max(cursor, stop), end))
        if cursor < end:
            ranges.append((cursor, end))
        if ranges:
            gaps[region_id] = ranges
    return gaps


def _active_interval(child: Mapping[str, Any], parent: Mapping[str, Any] | None) -> tuple[float, float]:
    """The years a link holds: the intersection of both lifespans, `parent` being None for the world."""
    ends = [child] if parent is None else [child, parent]
    return (
        max((region["startYear"] for region in ends if region["startYear"] is not None), default=-inf),
        min((region["endYear"] for region in ends if region["endYear"] is not None), default=inf),
    )


def _check_coverage(graph: dict[str, Any], nodes: dict[str, dict[str, Any]], report: Report) -> None:
    """Each selectable year a region exists must have a parent: at least one of its parent edges holds then.

    A gap is curated upstream (attach the region to the nearest entity that exists then), never tolerated by the
    contract. All gaps of a region go in one message: the importer shows only the first error.
    """
    gaps = parent_coverage_gaps(nodes.values(), min_year=graph["minYear"], max_year=graph["maxYear"])
    for region_id, ranges in gaps.items():
        listed = ", ".join(f"[{start}, {end})" for start, end in ranges)
        report(region_id, "parents", f"no parent covers {listed}")


def _check_cycles(edges: list[_Edge], report: Report) -> None:
    """No parent chain may lead back to its child through active edges of any relation. Disjoint cycles across years
    are fine."""
    events: list[tuple[float, int, int]] = []
    for index, edge in enumerate(edges):
        events.append((edge.start, 1, index))
        if edge.end != inf:
            events.append((edge.end, 0, index))
    events.sort()
    linked: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for year, kind, index in events:
        edge = edges[index]
        if kind == 1 and _reaches(linked, edge.parent, edge.child):
            report(edge.child, edge.field, f"{edge.relation} parent {edge.parent} makes a cycle at {_year(year)}")
        linked[edge.child][edge.parent] += -1 if kind == 0 else 1


def _reaches(parents: dict[str, dict[str, int]], start: str, target: str) -> bool:
    """Whether `target` is reachable from `start` through parent links held by a positive count."""
    stack, seen = [start], {start}
    while stack:
        node = stack.pop()
        if node == target:
            return True
        for parent, count in parents.get(node, {}).items():
            if count > 0 and parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return False


def _is_empty(start: int | None, end: int | None) -> bool:
    return start is not None and end is not None and start >= end


def _span_message(label: str, start: int | None, end: int | None) -> str:
    return f"{label} [{_year(start)}, {_year(end)}) is empty or reversed"


def _year(value: float | None) -> str:
    if value is None or value in (inf, -inf):
        return "open"
    return str(int(value))
