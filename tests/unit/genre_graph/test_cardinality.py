import pytest
from the_music_tree_genre_graph import GraphValidationError

from grow.genre_graph.cardinality import check_classification_cardinality


class FakeGraph:
    def __init__(self, states):
        self._states = states

    def state(self, node_id):
        return self._states[node_id]


def payload(roots, *relations):
    return {
        "globalRoots": [{"nodeId": node_id} for node_id in roots],
        "relations": [{"childId": c, "parentId": p, "type": t} for c, p, t in relations],
    }


def test_one_classification_parent_then_accepted():
    check_classification_cardinality(
        FakeGraph({"g": "global", "c": "global"}), payload(["g"], ("c", "g", "classification"))
    )


def test_regional_genre_with_several_parents_then_accepted():
    check_classification_cardinality(
        FakeGraph({"a": "regional", "b": "regional", "c": "regional"}),
        payload([], ("c", "a", "classification"), ("c", "b", "classification")),
    )


def test_succession_does_not_count_as_classification_parent():
    check_classification_cardinality(
        FakeGraph(dict.fromkeys("abc", "global")),
        payload(["a"], ("c", "a", "classification"), ("c", "b", "succession")),
    )


def test_each_offending_genre_gets_a_line_sorted_by_id():
    states = dict.fromkeys(("y", "x", "a", "b"), "global")
    edges = [("y", "a", "classification"), ("y", "b", "classification")]
    edges += [("x", "b", "classification"), ("x", "a", "classification")]

    with pytest.raises(GraphValidationError) as error:
        check_classification_cardinality(FakeGraph(states), payload(["a"], *edges))

    assert str(error.value) == (
        "Global genre x has 2 classification parents: a (root a), b (no root)\n"
        "Global genre y has 2 classification parents: a (root a), b (no root)"
    )
    assert error.value.paths == (("x", "a"), ("x", "b"), ("y", "a"), ("y", "b"))
