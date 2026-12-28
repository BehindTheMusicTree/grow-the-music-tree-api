import pytest

from grow.genre_graph.roots import WORLD_ROOT_ID, partition_roots


def _payload(nodes, relations=(), global_roots=("rock", "jazz")):
    return {
        "nodes": [{"id": node} for node in nodes],
        "relations": [{"type": kind, "childId": child, "parentId": parent} for kind, child, parent in relations],
        "globalRoots": [{"nodeId": node} for node in global_roots],
    }


NODES = ("rock", "jazz", WORLD_ROOT_ID, "punk", "celtic")
PARENTS = (("classification", "punk", "rock"), ("classification", "celtic", WORLD_ROOT_ID))


def test_declared_roots_and_world_are_the_parentless_nodes():
    partition = partition_roots(_payload(NODES, PARENTS))
    assert partition.roles == {"rock": "global", "jazz": "global", WORLD_ROOT_ID: "world"}
    assert partition.missing == frozenset()
    assert partition.unexpected == frozenset()


def test_extra_parentless_overview_is_unexpected():
    partition = partition_roots(_payload(NODES, PARENTS[:1]))
    assert partition.unexpected == {"celtic"}
    assert partition.missing == frozenset()


def test_absent_world_is_missing():
    partition = partition_roots(_payload(("rock", "jazz")))
    assert partition.missing == {WORLD_ROOT_ID}


def test_world_under_a_parent_is_missing():
    partition = partition_roots(_payload(NODES, (*PARENTS, ("classification", WORLD_ROOT_ID, "rock"))))
    assert partition.missing == {WORLD_ROOT_ID}


def test_same_count_substitution_is_detected():
    partition = partition_roots(
        _payload(NODES, (*PARENTS[1:], ("classification", "jazz", "rock")), global_roots=("rock", "jazz"))
    )
    assert partition.missing == {"jazz"}
    assert partition.unexpected == {"punk"}


@pytest.mark.parametrize("kind", ["expression", "succession", "derivation", "influence"])
def test_only_classification_gives_a_parent(kind):
    partition = partition_roots(_payload(NODES, (*PARENTS, (kind, "jazz", "rock"))))
    assert partition.missing == frozenset()
    assert partition.unexpected == frozenset()


def test_overview_under_its_successor_is_not_unexpected():
    partition = partition_roots(_payload(NODES, (PARENTS[0], ("succession", "celtic", "rock"))))
    assert partition.unexpected == frozenset()
