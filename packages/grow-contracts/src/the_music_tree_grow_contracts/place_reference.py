"""Shape and rules of the places of the reference, shared by the pipeline that exports them and grow that publishes them.

The shape is written by hand rather than validated with `place_reference.schema.json`: both sides check tens of
thousands of places at once. `tests/test_place_reference.py` keeps the two in agreement.
"""

import json
import re
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

PLACE_KINDS = ("macro_region", "country", "subdivision", "district", "city", "cultural_region")
# A place of one of these kinds is drawn on the map, so it needs an outline; a city or a district is a point otherwise.
DRAWN_KINDS = frozenset({"country", "subdivision", "cultural_region", "macro_region"})
DECISION_ORIGINS = frozenset({"admin_parent", "manual", "p131", "p361", "p30", "p706", "natural_earth", "composition"})
OUTLINE_REASONS = frozenset(
    {"children_not_found", "partition_unproven", "exhaustiveness_not_relevant", "disputed_boundary"}
)
TRACKED_OUTLINE_REASONS = frozenset({"children_not_found", "partition_unproven"})
PARTITION_PROOFS = frozenset({"definition", "pending"})
RECIPE_USAGES = frozenset({"containment", "display"})
MASK_OPERATIONS = frozenset({"keep_parts", "drop_parts", "intersect", "subtract"})
# `root` means reviewed as having no administrative parent, so these parents do not contradict it.
ROOT_PARENT_KINDS = frozenset({"cultural_region", "macro_region"})

# The credits of the sources behind the facts, not behind the outlines.
PLACE_REFERENCE_CREDITS: tuple[dict[str, str | None], ...] = (
    {
        "credit": "Wikidata, CC0 1.0.",
        "license": "CC0-1.0",
        "licenseUrl": "https://creativecommons.org/publicdomain/zero/1.0/",
        "sourceUrl": "https://www.wikidata.org/",
        "citation": None,
    },
    {
        "credit": "Made with Natural Earth. Free vector and raster map data @ naturalearthdata.com.",
        "license": "public-domain",
        "licenseUrl": "https://www.naturalearthdata.com/about/terms-of-use/",
        "sourceUrl": "https://www.naturalearthdata.com/",
        "citation": None,
    },
    {
        "credit": "© OpenStreetMap contributors",
        "license": "ODbL-1.0",
        "licenseUrl": "https://opendatacommons.org/licenses/odbl/1-0/",
        "sourceUrl": "https://www.openstreetmap.org/copyright",
        "citation": None,
    },
    {
        "credit": "Glottolog languoid coordinates, CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/).",
        "license": "CC-BY-4.0",
        "licenseUrl": "https://creativecommons.org/licenses/by/4.0/",
        "sourceUrl": "https://github.com/glottolog/glottolog-cldf",
        "citation": None,
    },
)

_QID = r"Q[1-9][0-9]*"
_PLACE_ID = re.compile(rf"(?:{_QID}(?:@-?[1-9][0-9]*)?|ne:[^\s,]+)")
_BARE_QID = re.compile(rf"{_QID}(?:@-?[1-9][0-9]*)?")
_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_NE_UNIT = re.compile(r"(?:unit|admin):[^:]+:.+")
_OSM_RELATION = re.compile(r"[1-9][0-9]*:.+")


@dataclass(frozen=True)
class PlaceProblem:
    code: str
    place_id: str
    details: dict[str, Any]


class _Invalid(ValueError):
    def __init__(self, field: str):
        super().__init__(field)
        self.field = field


Check = Callable[[Any, str], None]


def _require(condition: bool, field: str) -> None:
    if not condition:
        raise _Invalid(field)


def _text(value: Any, field: str) -> None:
    _require(isinstance(value, str) and value.strip() != "", field)


def _any_text(value: Any, field: str) -> None:
    _require(isinstance(value, str), field)


def _bool(value: Any, field: str) -> None:
    _require(type(value) is bool, field)


def _year(value: Any, field: str) -> None:
    _require(type(value) is int and value != 0, field)


def _issue(value: Any, field: str) -> None:
    _require(type(value) is int and value > 0, field)


def _place_id(value: Any, field: str) -> None:
    _require(isinstance(value, str) and _PLACE_ID.fullmatch(value) is not None, field)


def _matches(pattern: re.Pattern) -> Check:
    def check(value: Any, field: str) -> None:
        _require(isinstance(value, str) and pattern.fullmatch(value) is not None, field)

    return check


def _one_of(values: Collection[str]) -> Check:
    def check(value: Any, field: str) -> None:
        _require(isinstance(value, str) and value in values, field)

    return check


def _nullable(inner: Check) -> Check:
    def check(value: Any, field: str) -> None:
        if value is not None:
            inner(value, field)

    return check


def _object(fields: Mapping[str, Check]) -> Check:
    def check(value: Any, field: str) -> None:
        _require(isinstance(value, dict), field)
        prefix = f"{field}." if field else ""
        for name in sorted(fields.keys() | value.keys()):
            _require(name in fields and name in value, f"{prefix}{name}")
            fields[name](value[name], f"{prefix}{name}")

    return check


def _list(inner: Check, key: Callable[[Any], Any] = lambda item: item, *, min_items: int = 0) -> Check:
    """A list of at least `min_items` items, sorted by `key`, without two items of the same key."""

    def check(value: Any, field: str) -> None:
        _require(isinstance(value, list) and len(value) >= min_items, field)
        for item in value:
            inner(item, field)
        keys = [key(item) for item in value]
        _require(all(first < second for first, second in pairwise(keys)), field)

    return check


def _coordinate(limit: int) -> Check:
    def check(value: Any, field: str) -> None:
        _require(isinstance(value, str) and _DECIMAL.fullmatch(value) is not None, field)
        _require(-limit <= float(value) <= limit, field)

    return check


def _part_key(part: Mapping) -> tuple:
    start, end = part["startYear"], part["endYear"]
    return (part["placeId"], start is not None, start or 0, end is None, end or 0)


_RECIPE_COMMON: dict[str, Check] = {
    "source": _any_text,
    "usage": _one_of(RECIPE_USAGES),
    "complete": _bool,
    "definition": _any_text,
    "issue": _nullable(_issue),
}
_RECIPE_FIELDS: dict[str, dict[str, Check]] = {
    # The outline is the union of the three: child places, Natural Earth admin units that are not places (by `ne_id`),
    # and Natural Earth selectors for what no child covers.
    "ne_units": {"members": _list(_place_id), "adminUnits": _list(_text), "units": _list(_matches(_NE_UNIT))},
    "osm": {"relations": _list(_matches(_OSM_RELATION), min_items=1)},
    "ohm": {"relation": _issue, "snapshot": _text},
    "cliopatria": {
        "name": _text,
        "fromYear": _year,
        "toYear": _year,
        "minLatitude": _nullable(_coordinate(90)),
    },
    "cod_ab": {"units": _list(_text, min_items=1)},
    "geoboundaries": {"shapes": _list(_text, min_items=1)},
    "pipeline_file": {"file": _text, "key": _text},
    "same_territory": {"placeId": _place_id},
    "own_plus_members": {"members": _list(_place_id, min_items=1)},
}
_RECIPES = {source: _object(_RECIPE_COMMON | fields) for source, fields in _RECIPE_FIELDS.items()}


def _recipe(value: Any, field: str) -> None:
    _require(isinstance(value, dict), field)
    source = value.get("source")
    _require(isinstance(source, str) and source in _RECIPES, f"{field}.source")
    _RECIPES[source](value, field)


_MASK = _object({"operation": _one_of(MASK_OPERATIONS), "name": _text, "fromYear": _year, "toYear": _year})
# A dated historical outline: the Cliopatria polity of that name over years that are both included.
_PERIOD_OUTLINE = _object(
    {
        "name": _text,
        "fromYear": _year,
        "toYear": _year,
        "definition": _text,
        "masks": _list(_MASK, lambda m: (m["operation"], m["name"], m["fromYear"], m["toYear"])),
    }
)


_PLACE = _object(
    {
        "label": _text,
        "kind": _one_of(PLACE_KINDS),
        "startYear": _nullable(_year),
        "endYear": _nullable(_year),
        "coordinates": _nullable(_object({"latitude": _coordinate(90), "longitude": _coordinate(180)})),
        "labelEligible": _nullable(_bool),
        "root": _bool,
        "identifiers": _object(
            {"naturalEarth": _list(_text), "iso": _list(_text), "wikidata": _list(_matches(re.compile(_QID)))}
        ),
        "partOf": _list(
            _object({"placeId": _place_id, "startYear": _nullable(_year), "endYear": _nullable(_year)}), _part_key
        ),
        "succeededBy": _list(_place_id),
        "periodOf": _nullable(_place_id),
        "rejectedParents": _list(
            _object({"placeId": _place_id, "origin": _one_of(DECISION_ORIGINS), "reason": _nullable(_text)}),
            lambda decision: decision["placeId"],
        ),
        "partition": _nullable(
            _object(
                {
                    "members": _list(_place_id),
                    "proof": _one_of(PARTITION_PROOFS),
                    "definition": _any_text,
                    "issue": _nullable(_issue),
                }
            )
        ),
        "recipe": _nullable(_recipe),
        "ownOutline": _nullable(
            _object(
                {
                    "reason": _nullable(_one_of(OUTLINE_REASONS)),
                    "definition": _any_text,
                    "issue": _nullable(_issue),
                }
            )
        ),
        "noGeometry": _nullable(_object({"reason": _text, "issue": _issue})),
        "periodOutlines": _list(_PERIOD_OUTLINE, lambda period: period["fromYear"]),
    }
)


def _shape_error(place_id: str, place: Any) -> str | None:
    """The first field of `place` that does not have the expected shape."""
    if _PLACE_ID.fullmatch(place_id) is None:
        return "id"
    try:
        _PLACE(place, "")
    except _Invalid as error:
        return error.field
    # What a single field cannot say.
    if _BARE_QID.fullmatch(place["label"]) or place["label"] != place["label"].strip():
        return "label"
    if (place["kind"] == "city") != (place["labelEligible"] is not None):
        return "labelEligible"
    recipe = place["recipe"]
    if (
        recipe is not None
        and recipe["source"] == "ne_units"
        and not any(recipe[field] for field in ("members", "adminUnits", "units"))
    ):
        return "recipe.units"
    for field, dated in [("", place), *(("partOf.", part) for part in place["partOf"])]:
        start, end = dated["startYear"], dated["endYear"]
        if start is not None and end is not None and start >= end:
            return f"{field}endYear"
    for period in place["periodOutlines"]:
        if period["fromYear"] > period["toYear"]:
            return "periodOutlines.toYear"
        if any(mask["fromYear"] > mask["toYear"] for mask in period["masks"]):
            return "periodOutlines.masks.toYear"
    return None


def _references(place: Mapping) -> Iterable[tuple[str, str]]:
    """Every `(field, place ID)` the place points to."""
    for part in place["partOf"]:
        yield "partOf", part["placeId"]
    for successor in place["succeededBy"]:
        yield "succeededBy", successor
    if place["periodOf"] is not None:
        yield "periodOf", place["periodOf"]
    for decision in place["rejectedParents"]:
        yield "rejectedParents", decision["placeId"]
    yield from _drawing_references(place)


def _drawing_references(place: Mapping) -> Iterable[tuple[str, str]]:
    """The places whose outline builds the outline of this one."""
    if place["partition"] is not None:
        for member in place["partition"]["members"]:
            yield "partition.members", member
    recipe = place["recipe"]
    if recipe is None:
        return
    for member in recipe.get("members", []):
        yield "recipe.members", member
    if recipe["source"] == "same_territory":
        yield "recipe.placeId", recipe["placeId"]


def _span(*dated: Mapping) -> tuple[float, float] | None:
    """The years, end excluded, when all of `dated` exist; None when never."""
    start = max(float("-inf") if d["startYear"] is None else d["startYear"] for d in dated)
    end = min(float("inf") if d["endYear"] is None else d["endYear"] for d in dated)
    return (start, end) if start < end else None


def _cycles(graph: Mapping[str, Collection[str]]) -> list[list[str]]:
    """The strongly connected components of `graph` that contain a cycle, each sorted (Tarjan, without recursion)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    cycles: list[list[str]] = []
    for root in sorted(graph):
        if root in index:
            continue
        work = [(root, iter(sorted(graph.get(root, ()))))]
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            child = next(children, None)
            if child is None:
                work.pop()
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[node])
                if low[node] == index[node]:
                    component = []
                    while not component or component[-1] != node:
                        component.append(stack.pop())
                        on_stack.discard(component[-1])
                    if len(component) > 1 or node in graph.get(node, ()):
                        cycles.append(sorted(component))
            elif child not in index:
                index[child] = low[child] = len(index)
                stack.append(child)
                on_stack.add(child)
                work.append((child, iter(sorted(graph.get(child, ())))))
            elif child in on_stack:
                low[node] = min(low[node], index[child])
    return cycles


def _parent_cycles(edges: Mapping[str, Mapping[str, list[tuple[float, float]]]]) -> set[tuple[str, ...]]:
    """The cycles of parent links that are all active in one same year."""
    found: set[tuple[str, ...]] = set()
    for component in _cycles(edges):
        inside = set(component)
        links = [
            (child, parent, span)
            for child in component
            for parent, spans in edges[child].items()
            if parent in inside
            for span in spans
        ]
        # A year common to all the links of a cycle exists only if the latest of their starts is one.
        for year in sorted({span[0] for _, _, span in links}):
            active: dict[str, set[str]] = defaultdict(set)
            for child, parent, (start, end) in links:
                if start <= year < end:
                    active[child].add(parent)
            found.update(tuple(cycle) for cycle in _cycles(active))
    return found


def _period_problems(places: Mapping[str, Mapping]) -> Iterable[PlaceProblem]:
    periods: dict[str, list[str]] = defaultdict(list)
    for place_id, place in places.items():
        qid, separator, year = place_id.partition("@")
        if not separator:
            continue
        periods[qid].append(place_id)
        if place["startYear"] != int(year):
            yield PlaceProblem("period_start_mismatch", place_id, {"startYear": place["startYear"]})
    for qid, ids in periods.items():
        if qid in places:
            yield PlaceProblem("period_beside_item", qid, {"periods": sorted(ids)})
        ids.sort(key=lambda place_id: int(place_id.partition("@")[2]))
        for first, second in pairwise(ids):
            if _span(places[first], places[second]) is not None:
                yield PlaceProblem("periods_overlap", second, {"with": first})


def _link_problems(places: Mapping[str, Mapping], active: Mapping[str, Mapping]) -> Iterable[PlaceProblem]:
    parent_edges: dict[str, dict[str, list[tuple[float, float]]]] = defaultdict(lambda: defaultdict(list))
    drawing_edges: dict[str, set[str]] = defaultdict(set)
    for place_id, place in active.items():
        for field, target in sorted(set(_references(place))):
            if target not in places:
                yield PlaceProblem("unknown_place", place_id, {"field": field, "placeId": target})
            elif target not in active:
                yield PlaceProblem("retired_place", place_id, {"field": field, "placeId": target})
        drawing_edges[place_id].update(target for _, target in _drawing_references(place) if target in active)

        parents = {part["placeId"] for part in place["partOf"]}
        parent_kinds = {parent: active[parent]["kind"] for parent in parents if parent in active}
        if place["kind"] == "district" and not {"city", "district"} & set(parent_kinds.values()):
            yield PlaceProblem("parent_kind", place_id, {"parents": sorted(parents)})
        if place["kind"] not in ("city", "district"):
            for parent in sorted(p for p, kind in parent_kinds.items() if kind == "city"):
                yield PlaceProblem("parent_kind", place_id, {"parents": [parent]})

        never: set[str] = set()
        for part in place["partOf"]:
            parent = part["placeId"]
            if parent not in active:
                continue
            span = _span(place, part, active[parent])
            if span is None:
                never.add(parent)
            else:
                parent_edges[place_id][parent].append(span)
        for parent in sorted(never):
            yield PlaceProblem("parent_without_overlap", place_id, {"parent": parent})

        administrative = sorted(p for p in parents if parent_kinds.get(p) not in ROOT_PARENT_KINDS)
        if place["root"] and administrative:
            yield PlaceProblem("root_with_parent", place_id, {"parents": administrative})
        for decision in place["rejectedParents"]:
            if decision["placeId"] in parents:
                yield PlaceProblem("rejected_parent", place_id, {"parent": decision["placeId"]})

    for cycle in sorted(_parent_cycles(parent_edges)):
        yield PlaceProblem("parent_cycle", cycle[0], {"places": list(cycle)})
    for cycle in _cycles(drawing_edges):
        yield PlaceProblem("partition_cycle", cycle[0], {"places": cycle})


def _outline_problems(place_id: str, place: Mapping) -> Iterable[PlaceProblem]:
    partition, own = place["partition"], place["ownOutline"]
    if partition is not None:
        if not partition["members"]:
            yield PlaceProblem("partition_without_members", place_id, {})
        elif len(partition["members"]) == 1:
            yield PlaceProblem("partition_single_member", place_id, {"member": partition["members"][0]})
        outlines = [field for field in ("recipe", "ownOutline") if place[field] is not None]
        if outlines:
            yield PlaceProblem("partition_with_outline", place_id, {"fields": outlines})
        if partition["proof"] == "definition" and not partition["definition"].strip():
            yield PlaceProblem("definition_missing", place_id, {"field": "partition"})
        if partition["proof"] == "pending" and partition["issue"] is None:
            yield PlaceProblem("issue_missing", place_id, {"field": "partition"})
    if own is not None and own["reason"] in TRACKED_OUTLINE_REASONS and own["issue"] is None:
        yield PlaceProblem("issue_missing", place_id, {"field": "ownOutline"})

    sources = [field for field in ("partition", "recipe") if place[field] is not None]
    # The pipeline ignores the Natural Earth polygons of a place that has ended.
    if place["identifiers"]["naturalEarth"] and place["endYear"] is None:
        sources.append("natural_earth")
    if place["noGeometry"] is not None:
        if sources:
            yield PlaceProblem("exempt_with_geometry", place_id, {"sources": sources})
    elif not sources and place["kind"] in DRAWN_KINDS:
        yield PlaceProblem("outline_missing", place_id, {})

    for first, second in pairwise(place["periodOutlines"]):
        if first["toYear"] >= second["fromYear"]:
            yield PlaceProblem("period_outlines_overlap", place_id, {"fromYear": second["fromYear"]})

    for decision in place["rejectedParents"]:
        if decision["origin"] == "manual" and decision["reason"] is None:
            yield PlaceProblem("reason_missing", place_id, {"parent": decision["placeId"]})


def _ordered(problems: Iterable[PlaceProblem]) -> list[PlaceProblem]:
    return sorted(problems, key=lambda p: (p.place_id, p.code, json.dumps(p.details, sort_keys=True)))


def place_problems(
    places: Mapping[str, Any], retired: Collection[str] = (), *, shape_checked: Collection[str] = ()
) -> list[PlaceProblem]:
    """Every problem of a complete set of places, by `(place_id, code)`.

    A `retired` place only has its shape checked. A place of invalid shape returns only the `invalid_place` problems,
    since the other rules read the shape. The shape of the `shape_checked` places is trusted: it depends on the place
    alone, so a caller may skip it for values it already validated.
    """
    invalid = [
        PlaceProblem("invalid_place", place_id, {"field": field})
        for place_id, place in places.items()
        if place_id not in shape_checked and (field := _shape_error(place_id, place)) is not None
    ]
    if invalid:
        return _ordered(invalid)
    active = {place_id: place for place_id, place in places.items() if place_id not in retired}
    problems = [*_period_problems(active), *_link_problems(places, active)]
    for place_id, place in active.items():
        problems.extend(_outline_problems(place_id, place))
    return _ordered(problems)


def place_reference_errors(document: Any) -> list[str]:
    """One error per violation of the `place_reference` document: its envelope, then the rules of its places."""
    if not isinstance(document, dict) or not isinstance(document.get("places"), dict):
        return ["places must be an object keyed by place ID"]
    if not document["places"]:
        return ["places must not be empty"]
    # Imported here: the package imports this module while it loads.
    from . import first_error  # noqa: PLC0415

    # The places are left to `place_problems`, far faster than the schema on a whole reference.
    if envelope := first_error("place_reference", {**document, "places": {}}):
        return [envelope]
    return [
        f"{p.place_id}: {p.code} {json.dumps(p.details, sort_keys=True)}" for p in place_problems(document["places"])
    ]
