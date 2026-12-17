"""Effective identities of the genre graph: a merge source stands for the end of its merge chain.

Pure functions, no ORM: the curation rules and the write paths project placements through them."""

from collections.abc import Mapping


def resolve_merges(merges: Mapping[str, str]) -> tuple[dict[str, str], set[str]]:
    """Each merge source mapped to the end of its chain, and the sources whose chain loops.

    A looping source maps to itself: no identity is defined for it, so the caller reports it instead of placing
    anything under it."""
    resolved: dict[str, str] = {}
    looping: set[str] = set()
    for source in merges:
        path, target = [source], merges[source]
        while target in merges and target not in path:
            path.append(target)
            target = merges[target]
        if target in merges:
            looping.update(path)
        else:
            resolved[source] = target
    for source in looping:
        resolved[source] = source
    return resolved, looping
