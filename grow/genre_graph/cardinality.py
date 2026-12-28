from collections.abc import Iterable

from the_music_tree_genre_graph import GenreGraph, GraphValidationError

from grow.genre_graph.roots import declared_root_ids


def check_classification_cardinality(graph: GenreGraph, payload: dict) -> None:
    """Refuse a graph where a global genre has several classification parents: the only way it can reach several
    roots. genre-graph already refuses cycles, a global root with a parent, a global genre with neither parent nor
    root and a classification between different states."""
    classified: dict[str, set[str]] = {}
    parents: dict[str, set[str]] = {}
    for relation in payload["relations"]:
        if relation["type"] in {"classification", "succession"}:
            parents.setdefault(relation["childId"], set()).add(relation["parentId"])
        if relation["type"] == "classification":
            classified.setdefault(relation["childId"], set()).add(relation["parentId"])
    offenders = {
        child: sorted(candidates)
        for child, candidates in classified.items()
        if len(candidates) > 1 and graph.state(child) == "global"
    }
    if not offenders:
        return
    roots = declared_root_ids(payload)
    lines = [
        f"Global genre {child} has {len(candidates)} classification parents: "
        + ", ".join(f"{parent} ({_describe_roots(parent, parents, roots)})" for parent in candidates)
        for child, candidates in sorted(offenders.items())
    ]
    raise GraphValidationError(
        "\n".join(lines),
        paths=[(child, parent) for child, candidates in sorted(offenders.items()) for parent in candidates],
    )


def _describe_roots(node_id: str, parents: dict[str, set[str]], roots: Iterable[str]) -> str:
    if node_id in roots:
        return f"root {node_id}"
    seen, pending = set(), [node_id]
    while pending:
        for parent in parents.get(pending.pop(), ()):
            if parent not in seen:
                seen.add(parent)
                pending.append(parent)
    reached = sorted(seen.intersection(roots))
    return f"root {', '.join(reached)}" if reached else "no root"
