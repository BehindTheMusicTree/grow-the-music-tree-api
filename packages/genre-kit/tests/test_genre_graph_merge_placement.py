"""Placement of a merge follows the placement keeper, as Gold's DESIGN.md "Placement of a merge" states."""

import pytest
from the_music_tree_genre_graph.graph import GenreGraph
from the_music_tree_genre_graph.validation import GraphValidationError


def ref(key):
    return f"LOCAL:{key.lower()}"


def provenance(key):
    return {"decisionId": key, "source": "fixture", "rationale": "Synthetic test decision"}


def genre(key, scene=None):
    node = {"id": ref(key), "name": key, "isOverview": False}
    if scene is not None:
        node["scene"] = scene
    return node


def classification(child, parent):
    return {"childId": ref(child), "parentId": ref(parent), "type": "classification", "provenance": provenance(child)}


def build(nodes, relations, roots=("P",)):
    return {
        "contractVersion": 9,
        "curationExportedOn": "2026-11-14T00:00:00Z",
        "nodes": [genre(key) if isinstance(key, str) else key for key in nodes],
        "relations": relations,
        "globalRoots": [{"nodeId": ref(key), "provenance": provenance(key)} for key in roots],
    }


def parents(graph, key):
    return graph.parents(ref(key), "classification")


@pytest.fixture
def two_parents():
    """S under A, T under B, C under S: A and B are distinct, both global, both under the root P."""
    return build(
        ["P", "A", "B", "S", "T", "C"],
        [
            classification("A", "P"),
            classification("B", "P"),
            classification("S", "A"),
            classification("T", "B"),
            classification("C", "S"),
        ],
    )


def test_merge_keeps_the_target_parents_and_drops_the_source_parents(two_parents):
    merged = GenreGraph(two_parents).merged(ref("S"), ref("T"), provenance("m"), operation="merge")
    assert parents(merged, "T") == {ref("B")}
    assert parents(merged, "C") == {ref("T")}
    assert ref("S") not in merged.node_ids


def test_replace_hands_the_source_placement_to_the_target(two_parents):
    merged = GenreGraph(two_parents).merged(ref("S"), ref("T"), provenance("m"), operation="replace")
    assert parents(merged, "T") == {ref("A")}
    assert parents(merged, "C") == {ref("T")}


def test_merge_is_the_default_operation(two_parents):
    default = GenreGraph(two_parents).merged(ref("S"), ref("T"), provenance("m"))
    explicit = GenreGraph(two_parents).merged(ref("S"), ref("T"), provenance("m"), operation="merge")
    assert default.to_payload() == explicit.to_payload()


def test_unknown_operation_is_refused(two_parents):
    with pytest.raises(GraphValidationError, match="Unknown merge operation"):
        GenreGraph(two_parents).merged(ref("S"), ref("T"), provenance("m"), operation="absorb")


def test_merge_keeps_the_target_root_status_and_replace_takes_the_donor_status():
    payload = build(["P", "S", "T"], [classification("S", "P")], roots=("P", "T"))
    kept = GenreGraph(payload).merged(ref("S"), ref("T"), provenance("m"), operation="merge")
    assert {root["nodeId"] for root in kept.to_payload()["globalRoots"]} == {ref("P"), ref("T")}
    assert parents(kept, "T") == frozenset()


def test_replace_of_a_root_donor_makes_the_target_a_root():
    payload = build(["P", "S", "T", "X"], [classification("X", "P"), classification("T", "X")], roots=("P", "S"))
    replaced = GenreGraph(payload).merged(ref("S"), ref("T"), provenance("m"), operation="replace")
    assert {root["nodeId"] for root in replaced.to_payload()["globalRoots"]} == {ref("P"), ref("T")}
    assert parents(replaced, "T") == frozenset()


def test_merge_of_a_root_donor_into_its_child_is_refused_when_the_target_has_no_parent():
    payload = build(["P", "S", "T"], [classification("T", "S")], roots=("S",))
    with pytest.raises(GraphValidationError):
        GenreGraph(payload).merged(ref("S"), ref("T"), provenance("m"), operation="merge")


def test_scene_of_the_source_is_taken_when_the_target_has_none():
    payload = build(
        [genre("P"), genre("S", scene="underground"), genre("T")],
        [classification("S", "P"), classification("T", "P")],
    )
    merged = GenreGraph(payload).merged(ref("S"), ref("T"), provenance("m"), operation="merge")
    assert merged.node(ref("T")).get("scene") == "underground"


def test_scenes_that_differ_are_refused():
    payload = build(
        [genre("P"), genre("S", scene="commercial"), genre("T", scene="underground")],
        [classification("S", "P"), classification("T", "P")],
    )
    with pytest.raises(GraphValidationError, match="scene"):
        GenreGraph(payload).merged(ref("S"), ref("T"), provenance("m"))


def test_merge_does_not_mutate_the_input_graph(two_parents):
    graph = GenreGraph(two_parents)
    before = graph.to_payload()
    graph.merged(ref("S"), ref("T"), provenance("m"), operation="replace")
    assert graph.to_payload() == before


def test_merge_of_a_root_source_keeps_the_non_root_target_under_its_parent():
    payload = build(["P", "A", "S", "T"], [classification("A", "P"), classification("T", "A")], roots=("P", "S"))
    merged = GenreGraph(payload).merged(ref("S"), ref("T"), provenance("m"), operation="merge")
    assert parents(merged, "T") == {ref("A")}
    assert {root["nodeId"] for root in merged.to_payload()["globalRoots"]} == {ref("P")}
