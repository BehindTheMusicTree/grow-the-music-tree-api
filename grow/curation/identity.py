"""Effective identities of the genre graph: a merge source stands for the end of its merge chain.

Pure functions, no ORM: the curation rules and the write paths project placements through them."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Resolution:
    """The merges read as one graph.

    `targets` maps each resolved source to its effective identity. A looping source maps to itself and is listed in
    `looping`: no identity is defined for it, so nothing is placed under it. A source with several targets, or whose
    chain reaches one, is `unresolved`: it has no identity, so no target is chosen for it (`targets` omits it)."""

    targets: dict[str, str] = field(default_factory=dict)
    looping: set[str] = field(default_factory=set)
    conflicts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    unresolved: set[str] = field(default_factory=set)


def resolve_pairs(pairs: Iterable[tuple[str, str]]) -> Resolution:
    """Resolve the (source, target) merge pairs in one pass, memoizing each chain's outcome."""
    targets_by_source: dict[str, set[str]] = {}
    for source, target in pairs:
        targets_by_source.setdefault(source, set()).add(target)
    conflicts = {source: tuple(sorted(found)) for source, found in sorted(targets_by_source.items()) if len(found) > 1}
    next_of = {source: next(iter(found)) for source, found in targets_by_source.items() if len(found) == 1}

    # Outcome per source: its identity ("target"), a loop, or unresolved. Chains are walked once and shared.
    outcome: dict[str, tuple[str, str | None]] = {}
    for start in sorted(next_of):
        path: list[str] = []
        on_path: set[str] = set()
        node = start
        while True:
            if node in outcome:
                result = outcome[node]
                break
            if node in conflicts:
                result = ("unresolved", None)
                break
            if node not in next_of:
                result = ("target", node)
                break
            if node in on_path:
                result = ("loop", None)
                break
            on_path.add(node)
            path.append(node)
            node = next_of[node]
        for member in path:
            outcome[member] = result

    resolution = Resolution(conflicts=conflicts, unresolved=set(conflicts))
    for source, (kind, identity) in outcome.items():
        if kind == "target" and identity is not None:
            resolution.targets[source] = identity
        elif kind == "loop":
            resolution.targets[source] = source
            resolution.looping.add(source)
        else:
            resolution.unresolved.add(source)
    return resolution


def chain_operations(source: str, links: Mapping[str, tuple[str, str | None]], end: str) -> list[str | None]:
    """The operations of the direct merge rules from `source` to its effective identity `end`, in order.

    `links` maps each source to its direct (target, operation). A replace hands its id to the end of its chain only when
    every link after it keeps handing ids on: a later merge keeps the end's id and redirects the donor's instead."""
    operations: list[str | None] = []
    node = source
    while node != end:
        target, operation = links[node]
        operations.append(operation)
        node = target
    return operations
