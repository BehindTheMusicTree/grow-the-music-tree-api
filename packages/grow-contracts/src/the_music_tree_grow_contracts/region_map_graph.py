"""Semantic checks of the dated region map graph: what the `region_map_graph` schema cannot express.

Intervals are `[startYear, endYear)`, null being open. An edge holds for the intersection of its own interval with both
regions' intervals (the effective interval), and an empty effective interval is an error.

Relations: `political` (administrative parentage; `political -> world` is independence), `cultural` (area membership;
a top-level area links to the world) and `point` (city attachment). The world takes only political and cultural edges.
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
    """Collect semantic errors from a schema-valid dated graph, ordered by the ids they concern, then by field."""
    findings: list[tuple[tuple[str, str], str]] = []

    def report(owner: str, field: str, message: str) -> None:
        findings.append(((owner, field), message))

    if graph["minYear"] > graph["maxYear"]:
        report("", "minYear", f"minYear {graph['minYear']} is after maxYear {graph['maxYear']}")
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
    for region in graph["regions"]:
        if _is_empty(region["startYear"], region["endYear"]):
            report(region["id"], "span", _span_message("lifespan", region["startYear"], region["endYear"]))
    edges = _check_edges(nodes, report)
    _check_coverage(graph, nodes, edges, report)
    _check_overlaps_and_cycles(edges, report)
    _check_area_chains(edges, graph["minYear"], graph["maxYear"] + 1, report)
    findings.sort(key=lambda finding: finding[0])
    return [message for _, message in findings] + region_map_sources_errors(graph.get("sources"))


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


def _check_edges(nodes: dict[str, dict[str, Any]], report: Report) -> list[_Edge]:
    """Every parent entry names an existing region or the world, and its effective interval is not empty."""
    edges: list[_Edge] = []
    for region_id, region in nodes.items():
        for index, parent in enumerate(region["parents"]):
            field = f"parents[{index}]"
            parent_id, relation = parent["id"], parent["relation"]
            if parent_id == region_id:
                report(region_id, field, "must not be its own parent")
                continue
            if parent_id != WORLD and parent_id not in nodes:
                report(region_id, field, f"parent {parent_id!r} is not a region")
                continue
            if parent_id == WORLD and relation not in (POLITICAL, CULTURAL):
                report(region_id, field, f"the world only takes political or cultural parents, got {relation}")
                continue
            if _is_empty(parent["startYear"], parent["endYear"]):
                report(region_id, field, _span_message("edge", parent["startYear"], parent["endYear"]))
                continue
            starts = [region["startYear"], parent["startYear"]]
            ends = [region["endYear"], parent["endYear"]]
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
    """Each selectable year a region exists must have a role: at least one of its parent edges holds then.

    The selector bounds are inclusive, so coverage runs to `maxYear + 1`. A gap is missing evidence, never an implicit
    country: independence is an explicit political edge to the world.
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


def _check_overlaps_and_cycles(edges: list[_Edge], report: Report) -> None:
    """Sweep the change years, ends before starts, over the edges.

    A (child, parent, relation) may not overlap itself; a child may not hold a world and a non-world political parent at
    once, nor a political and a point parent; and no parent chain may lead back to its child through active edges of
    any relation (disjoint cycles across years are fine).
    """
    events: list[tuple[float, int, int]] = []
    for index, edge in enumerate(edges):
        events.append((edge.start, 1, index))
        if edge.end != inf:
            events.append((edge.end, 0, index))
    events.sort()
    active: dict[tuple[str, str, str], int] = defaultdict(int)
    linked: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    political: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    roles: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    contradicted: set[tuple[str, str]] = set()
    for year, kind, index in events:
        edge = edges[index]
        key = (edge.child, edge.parent, edge.relation)
        delta = -1 if kind == 0 else 1
        if kind == 0:
            active[key] -= 1
        else:
            if active[key] > 0:
                report(edge.child, edge.field, f"overlaps another {edge.relation} parent edge to {edge.parent}")
            if _reaches(linked, edge.parent, edge.child):
                report(edge.child, edge.field, f"{edge.relation} parent {edge.parent} makes a cycle at {_year(year)}")
            active[key] += 1
        linked[edge.child][edge.parent] += delta
        if edge.relation == POLITICAL:
            political[edge.child][edge.parent] += delta
        if edge.relation in (POLITICAL, POINT):
            other = POINT if edge.relation == POLITICAL else POLITICAL
            if kind == 1 and roles[edge.child][other] > 0 and (edge.child, "role") not in contradicted:
                contradicted.add((edge.child, "role"))
                report(edge.child, "parents", f"political and point parents overlap at {_year(year)}")
            roles[edge.child][edge.relation] += delta
        if edge.relation == POLITICAL and kind == 1:
            held = political[edge.child]
            if held.get(WORLD, 0) > 0 and any(count > 0 for parent, count in held.items() if parent != WORLD):
                if (edge.child, "world") not in contradicted:
                    contradicted.add((edge.child, "world"))
                    report(edge.child, "parents", f"political world and non-world parents overlap at {_year(year)}")


def _check_area_chains(edges: list[_Edge], window_start: int, window_end: int, report: Report) -> None:
    """An area is a region whose only active parents are cultural. Each such area must reach the world through active
    cultural links at every selectable year it holds one (`[window_start, window_end)`). A chain that ends at a political
    or point node is missing evidence. A state already in force at `window_start` is checked there.
    """
    events: list[tuple[float, int, int]] = []
    for index, edge in enumerate(edges):
        events.append((edge.start, 1, index))
        if edge.end != inf:
            events.append((edge.end, 0, index))
    events.sort()
    cultural: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    roles: dict[str, int] = defaultdict(int)
    reported: set[str] = set()
    position = 0
    while position < len(events):
        year = events[position][0]
        while position < len(events) and events[position][0] == year:
            _, kind, index = events[position]
            edge = edges[index]
            delta = -1 if kind == 0 else 1
            if edge.relation == CULTURAL:
                cultural[edge.child][edge.parent] += delta
            else:
                roles[edge.child] += delta
            position += 1
        next_year = events[position][0] if position < len(events) else inf
        if year >= window_end or next_year <= window_start:
            continue
        check_year = max(year, window_start)
        for child, parents in cultural.items():
            if child in reported or roles[child] > 0 or not any(count > 0 for count in parents.values()):
                continue
            if not _reaches(cultural, child, WORLD):
                reported.add(child)
                report(child, "parents", f"no cultural chain to world holds for area {child} at {_year(check_year)}")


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
