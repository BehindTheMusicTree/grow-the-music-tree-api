"""Project display labels without mutating graph identities, raw labels or relationships."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import combinations
from unicodedata import normalize

_KINDS = {
    "country": "country",
    "admin_unit": "administrative region",
    "city": "city",
    "cultural_region": "cultural region",
    "macro_region": "macro-region",
}
_DIMENSIONS = ("nature", "enclosing", "period")
_CANDIDATES = tuple(group for size in (1, 2, 3) for group in combinations(_DIMENSIONS, size))


@dataclass(frozen=True)
class NameFinding:
    name: str
    members: tuple[str, ...]
    missing: dict[str, tuple[str, ...]]


def _key(name: str) -> str:
    return " ".join(normalize("NFKC", name).casefold().split())


def _year(year: int) -> str:
    return f"{-year} BC" if year < 0 else str(year)


def _dimensions(place: dict) -> dict[str, str]:
    values = {}
    if kind := place.get("kind"):
        values["nature"] = _KINDS[kind]
    if enclosing := place.get("enclosing", {}).get("name", "").strip():
        values["enclosing"] = enclosing
    if start := place.get("startYear"):
        if end := place.get("endYear"):
            values["period"] = f"{_year(start)}\N{EN DASH}{_year(end)}"
        elif place.get("isOngoing"):
            values["period"] = f"since {_year(start)}"
    return values


def _qualify(raw: dict[str, str], evidence: dict[str, dict[str, str]], reserved: set[str]) -> dict[str, str]:
    for dimensions in _CANDIDATES:
        if not all(all(d in values for d in dimensions) for values in evidence.values()):
            continue
        candidate = {
            identity: f"{raw[identity]} ({', '.join(values[d] for d in dimensions)})"
            for identity, values in evidence.items()
        }
        keys = {_key(label) for label in candidate.values()}
        if len(keys) == len(candidate) and keys.isdisjoint(reserved):
            return candidate
    return {}


def resolve_overview_names(
    nodes: Iterable[dict], curated: Mapping[str, str]
) -> tuple[dict[str, str], list[NameFinding]]:
    groups: dict[str, list[str]] = defaultdict(list)
    variable = {}
    names = {}
    reserved = set()
    for node in nodes:
        identity, raw = node["id"], node["name"]
        reserved.add(_key(raw))
        label = raw
        if node["isOverview"]:
            names[identity] = label = curated.get(identity, raw)
            if identity not in curated:
                variable[identity] = node
        groups[_key(label)].append(identity)
    reserved.update(groups)

    proposals = {}
    owners: dict[str, set[str]] = defaultdict(set)
    findings = {}
    for key, members in groups.items():
        if len(members) < 2:
            continue
        evidence = {i: _dimensions(variable[i].get("place", {})) for i in members if i in variable}
        if not evidence:
            continue
        # A member without any evidence blocks every candidate on its own.
        missing = {i: _DIMENSIONS for i, values in evidence.items() if not values} or {
            i: tuple(d for d in _DIMENSIONS if d not in values)
            for i, values in evidence.items()
            if len(values) < len(_DIMENSIONS)
        }
        findings[key] = NameFinding(names[min(evidence)], tuple(sorted(members)), missing)
        proposal = _qualify(names, evidence, reserved)
        if proposal:
            proposals[key] = proposal
            for label in proposal.values():
                owners[_key(label)].add(key)

    # Decide simultaneously: two groups proposing the same label must both fall back.
    for key, proposal in proposals.items():
        if all(len(owners[_key(label)]) == 1 for label in proposal.values()):
            names.update(proposal)
            del findings[key]
    return names, [findings[key] for key in sorted(findings)]


def label_holder(
    nodes: Iterable[dict], curated: Mapping[str, str], identity: str, label: str, vacated: str | None = None
) -> str | None:
    """Id of another node already shown as `label` once `identity` takes it, or None when the label is free.

    `curated` is the state before the write, so the names are the ones shown now: removing the entry first would
    reshuffle the qualifications of other nodes. `vacated` is the key this write moves away from: it shows its raw name
    afterwards. An uncurated node also keeps its raw name taken, as the resolver reserves it."""
    nodes = list(nodes)
    shown, _ = resolve_overview_names(nodes, curated)
    target = _key(label)
    for node in nodes:
        if node["id"] == identity:
            continue
        if node["id"] == vacated:
            names = {node["name"]}
        else:
            names = {shown.get(node["id"], node["name"])}
            if node["id"] not in curated:
                names.add(node["name"])
        if target in {_key(name) for name in names}:
            return node["id"]
    return None
