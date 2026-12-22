"""The roots of the reference tree: the graph's `globalRoots`, plus World music as the one root of its own role."""

from dataclasses import dataclass

from the_music_tree_genre_graph import GraphValidationError
from the_music_tree_genre_kit.genre_graph.models import GenreGraphDataset
from the_music_tree_genre_kit.genre_graph.storage import current_payload

from grow.model.criteria.children.genre.Genre import Genre

WORLD_ROOT_ID = "Q205049"
ROOT_ROLES = ("global", "world")
_GLOBAL_ROLE, _WORLD_ROLE = ROOT_ROLES


@dataclass(frozen=True)
class RootPartition:
    roles: dict[str, str]
    missing: frozenset[str]
    unexpected: frozenset[str]


def partition_roots(payload: dict) -> RootPartition:
    """Compare the expected roots with the nodes that have no classification parent.

    Reads the raw payload, so a stored contract 8 graph is judged the same way as the current contract."""
    roles = {root["nodeId"]: _GLOBAL_ROLE for root in payload["globalRoots"]}
    roles[WORLD_ROOT_ID] = _WORLD_ROLE
    classified = {relation["childId"] for relation in payload["relations"] if relation["type"] == "classification"}
    actual = {node["id"] for node in payload["nodes"]} - classified
    expected = set(roles)
    return RootPartition(roles, frozenset(expected - actual), frozenset(actual - expected))


def root_contract(dataset: GenreGraphDataset) -> dict:
    """The wire representation of the roots of `dataset`, read inside its snapshot."""
    partition = partition_roots(current_payload(dataset))
    present = partition.roles.keys() - partition.missing
    identities = present | partition.unexpected
    genres = {
        identity: (tmt_id, name)
        for identity, tmt_id, name in Genre.objects.filter(genre_graph_id__in=identities).values_list(
            "genre_graph_id", "tmt_id", "_name"
        )
    }
    unbound = sorted(identities - genres.keys())
    if unbound:
        raise GraphValidationError(f"Reference graph roots without a genre: {unbound}")
    without_id = sorted(identity for identity in present if genres[identity][0] is None)
    if without_id:
        raise GraphValidationError(f"Reference graph roots without a tmtId: {without_id}")
    roots = sorted(
        ({"tmtId": genres[i][0], "name": genres[i][1], "role": partition.roles[i]} for i in present),
        key=lambda root: (ROOT_ROLES.index(root["role"]), root["tmtId"]),
    )
    return {
        "revision": str(dataset.revision),
        "curationExportedOn": dataset.curation_exported_on,
        "roots": roots,
        "missingRoots": [{"nodeId": i, "role": partition.roles[i]} for i in sorted(partition.missing)],
        "unexpectedRoots": [
            {"nodeId": i, "tmtId": genres[i][0], "name": genres[i][1]} for i in sorted(partition.unexpected)
        ],
    }
