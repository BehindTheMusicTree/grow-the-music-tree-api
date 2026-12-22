"""Semantic checks of the dated region map graph: what the `region_map_graph` schema cannot express.

Intervals are `[startYear, endYear)`, null being open. Only entities carry dates: a parent link holds exactly while both
its endpoints do, so its effective interval is the intersection of the two regions' intervals (`world` is always
active). An empty effective interval is an error, and so is a selectable year in which a region exists without any
active parent.

Relations: `political` (administrative parentage), `cultural` (area membership) and `point` (city attachment, reserved
for cities). The world takes only cultural parents, and only macro-regions and cultural regions may take it.
"""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from math import inf
from typing import Any

from .region_map_sources import region_map_sources_errors

WORLD = "world"
POLITICAL = "political"
CULTURAL = "cultural"
POINT = "point"
CITY = "city"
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
    for region in graph["regions"]:
        _check_drawing(region, report)
        _check_lineage(region, nodes, report)
        if _is_empty(region["startYear"], region["endYear"]):
            report(region["id"], "span", _span_message("lifespan", region["startYear"], region["endYear"]))
    edges = _check_edges(nodes, report)
    _check_coverage(graph, nodes, edges, report)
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
            if relation == POINT and kind != CITY:
                report(region_id, field, f"relation point is reserved for cities, not {kind}")
            if kind == CITY and relation != POINT:
                report(region_id, field, f"a city takes only point parents, got {relation}")
            starts = [region["startYear"]]
            ends = [region["endYear"]]
            if parent_id != WORLD:
                starts.append(nodes[parent_id]["startYear"])
                ends.append(nodes[parent_id]["endYear"])
            start = max((s for s in starts if s is not None), default=-inf)
            end = min((e for e in ends if e is not None), default=inf)
            if start >= end:
                report(region_id, field, f"effective interval [{_year(start)}, {_year(end)}) to {parent_id} is empty")
                continue
            edges.append(_Edge(region_id, field, parent_id, relation, start, end))
    return edges


def _check_coverage(
    graph: dict[str, Any], nodes: dict[str, dict[str, Any]], edges: list[_Edge], report: Report
) -> None:
    """Each selectable year a region exists must have a parent: at least one of its parent edges holds then.

    The selector bounds are inclusive, so coverage runs to `maxYear + 1`, past years included. A gap is curated upstream
    (attach the region to the nearest entity that exists then), never tolerated by the contract.
    """
    by_child: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for edge in edges:
        by_child[edge.child].append((edge.start, edge.end))
    for region_id, region in nodes.items():
        start = max(region["startYear"] if region["startYear"] is not None else -inf, graph["minYear"])
        end = min(region["endYear"] if region["endYear"] is not None else inf, graph["maxYear"] + 1)
        if start >= end:
            continue
        intervals = sorted(by_child[region_id])
        cursor = start
        for edge_start, edge_end in intervals:
            if cursor >= end or edge_start > cursor:
                break
            cursor = max(cursor, edge_end)
        if cursor < end:
            gap_end = min([end, *(edge_start for edge_start, _ in intervals if edge_start > cursor)])
            report(region_id, "parents", f"no parent covers [{_year(cursor)}, {_year(gap_end)})")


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
