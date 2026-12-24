"""Project display labels without mutating graph identities, raw labels or relationships."""

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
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
_DIMENSIONS = ("nature", "countries", "enclosing", "period")
_CANDIDATES = tuple(group for size in range(1, len(_DIMENSIONS) + 1) for group in combinations(_DIMENSIONS, size))
_MAX_COUNTRIES = 3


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
    if 0 < len(countries := place.get("countries", [])) <= _MAX_COUNTRIES:
        values["countries"] = ", ".join(sorted((country["name"] for country in countries), key=str.casefold))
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


def label_holders(
    nodes: Iterable[dict],
    curated: Mapping[str, str],
    labels: Mapping[str, str],
    vacated: Collection[str] = (),
    live_names: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Refused keys of a batch that writes `labels` (key -> label), mapped to the id of the node already shown as the label.

    Judged on `curated`, the state before the batch: a state reached mid-batch passes through clashes that the final
    state does not have. `vacated` keys move away from their entry and show their raw name afterwards. A curated node
    shows its curated label. An uncurated `LOCAL:` non-overview node shows its `live_names` entry alone, since a rename
    writes no override for it. Any other uncurated node also keeps its raw name taken, as the resolver reserves it. Written keys
    occupy only their new label, so they can clash with each other."""
    nodes = list(nodes)
    shown, _ = resolve_overview_names(nodes, curated)
    live_names = live_names or {}
    occupied: dict[str, set[str]] = {}
    for node in nodes:
        identity, raw = node["id"], node["name"]
        if identity in labels:
            names = {labels[identity]}
        elif identity in vacated:
            names = {raw}
        elif identity in curated:
            names = {curated[identity]}
        elif identity in live_names:
            names = {live_names[identity]}
        else:
            names = {shown.get(identity, raw), raw}
        occupied[identity] = {_key(name) for name in names}
    for identity, label in labels.items():
        occupied.setdefault(identity, {_key(label)})
    holders = {}
    for identity, label in labels.items():
        target = _key(label)
        holder = next((other for other, keys in occupied.items() if other != identity and target in keys), None)
        if holder is not None:
            holders[identity] = holder
    return holders


def label_holder(
    nodes: Iterable[dict], curated: Mapping[str, str], identity: str, label: str, vacated: str | None = None
) -> str | None:
    """Id of another node already shown as `label` once `identity` takes it, or None when the label is free."""
    return label_holders(nodes, curated, {identity: label}, () if vacated is None else (vacated,)).get(identity)
