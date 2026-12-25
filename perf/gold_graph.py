"""Seed helpers shared by perf/conftest.py and scripts/seed_dev_db.py (pure Python, no Django).

The pinned benchmark graph (`1_genre_graph.json.gz`) is posted as the pipeline posts it, to `genres/graph/import-runs/`.
Until the first contract 9 Gold refresh, the v8 seed uses synthetic `perf:contract-9` edges: 766 single global
originals become expressions and the three ambiguous parents of Q2913982 become derivations. The G1 fixture also
keeps one classification parent per global genre (the display parent when present, otherwise the smallest identity),
removing 78 links from 53 genres. Benchmark only; never infer editorial decisions from these edges.
Songs carry a genre name only, so the assignments part resolves each name to a graph node.
"""

import gzip
import json
from collections import defaultdict
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
GRAPH = "1_genre_graph.json.gz"
SONGS = "2_songs.json.gz"
SOURCE = "fixture:perf-gold-songs"

# Gold song exports naming a genre that no graph node carries. Pinned exactly: a new anomaly, or one that
# disappears after a re-pin, fails the seed instead of silently changing the measured data.
UNRESOLVED_GENRE_NAMES = {"deathcore": 5}

# Names carried by several graph nodes, with the one the song exports mean ("New wave" the genre, not the French
# hip hop movement). A pinned name must still be ambiguous, so a re-pin that removes the clash fails the seed.
AMBIGUOUS_GENRE_CHOICES = {"new wave": "Q187760"}


def load_graph() -> dict:
    with gzip.open(FIXTURES / GRAPH) as file:
        return json.load(file)


def load_songs() -> list[dict]:
    with gzip.open(FIXTURES / SONGS) as file:
        return json.load(file)


def _provenance(decision: str, rationale: str) -> dict:
    return {"decisionId": decision, "source": SOURCE, "rationale": rationale}


def import_body(graph: dict) -> dict:
    """Every identity maps to null: the importer adopts or creates the genre of each node."""
    return {
        "graph": graph,
        "mapping": {node["id"]: None for node in graph["nodes"]},
        "expectedRevision": None,
    }


def _global_ids(graph: dict) -> set[str]:
    children: dict[str, list[str]] = defaultdict(list)
    for relation in graph["relations"]:
        if relation["type"] == "classification":
            children[relation["parentId"]].append(relation["childId"])
    seen: set[str] = set()
    stack = [root["nodeId"] for root in graph["globalRoots"]]
    while stack:
        node = stack.pop()
        if node not in seen:
            seen.add(node)
            stack.extend(children[node])
    return seen


def resolve_songs(graph: dict, songs: list[dict]) -> dict[str, str | None]:
    """musicbrainz_recording_id → node id. A global node wins over any other; a name that is ambiguous within
    one of the two groups, or absent from both, is an error unless pinned in UNRESOLVED_GENRE_NAMES."""
    global_ids = _global_ids(graph)
    groups: dict[bool, dict[str, list[str]]] = {True: defaultdict(list), False: defaultdict(list)}
    for node in graph["nodes"]:
        if not node["isOverview"]:
            groups[node["id"] in global_ids][node["name"].lower()].append(node["id"])
    resolved: dict[str, str | None] = {}
    unresolved: dict[str, int] = defaultdict(int)
    for song in songs:
        name = song.get("genre_name")
        if not name:
            resolved[song["musicbrainz_recording_id"]] = None
            continue
        for is_global in (True, False):
            matches = groups[is_global].get(name.lower(), [])
            if len(matches) > 1 and AMBIGUOUS_GENRE_CHOICES.get(name.lower()) in matches:
                matches = [AMBIGUOUS_GENRE_CHOICES[name.lower()]]
            if len(matches) > 1:
                raise ValueError(f"Ambiguous genre name among {'global' if is_global else 'other'} nodes: {name!r}")
            if matches:
                resolved[song["musicbrainz_recording_id"]] = matches[0]
                break
        else:
            unresolved[name.lower()] += 1
            resolved[song["musicbrainz_recording_id"]] = None
    if dict(unresolved) != UNRESOLVED_GENRE_NAMES:
        raise ValueError(f"Unresolved genre names {dict(unresolved)} differ from the pinned {UNRESOLVED_GENRE_NAMES}")
    return resolved


def songs_part(songs: list[dict]) -> bytes:
    return gzip.compress("".join(json.dumps({"first_release_year": None, **song}) + "\n" for song in songs).encode())


def assignments_part(resolved: dict[str, str | None]) -> bytes:
    lines = []
    for recording, identity in resolved.items():
        # Every imported song needs a row; one without a resolved genre is imported unassigned.
        evidence = [_provenance(f"song-{recording}", "Gold song export genre_name, approximate conversion.")]
        assignments = {} if identity is None else {identity: evidence}
        lines.append(json.dumps({"musicbrainz_recording_id": recording, "assignments": assignments}) + "\n")
    return gzip.compress("".join(lines).encode())


def run_body(revisions: dict, *, songs: int = 1, assignments: int = 1) -> dict:
    """Reviewed run metadata from the GET genres/graph/ tokens."""
    return {
        "graph_revision": revisions["revision"],
        "membership_revision": revisions["membershipRevision"],
        "expected_parts": {"songs": songs, "assignments": assignments},
    }
