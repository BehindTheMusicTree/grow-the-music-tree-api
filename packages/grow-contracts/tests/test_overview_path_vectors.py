from the_music_tree_grow_contracts import place_graph_parts
from the_music_tree_grow_contracts.vectors import load_overview_path_vectors


def test_vectors_are_versioned_and_cases_are_unique() -> None:
    vectors = load_overview_path_vectors()
    ids = [case["id"] for case in vectors["cases"]]
    assert vectors["version"] == 1
    assert len(ids) == len(set(ids)) and ids


def test_reader_gives_the_expected_edges() -> None:
    for case in load_overview_path_vectors()["cases"]:
        edges = place_graph_parts(case["index"]).edges

        assert [[child, parent] for child, parent, _, _ in edges] == case["expectedEdges"], case["id"]


def test_expected_parents_are_known_planned_or_root_overviews() -> None:
    vectors = load_overview_path_vectors()
    for case in vectors["cases"]:
        known = set(place_graph_parts(case["index"]).overviews.values())
        planned = {target["overviewId"] for target in case["expected"]}
        for target in case["expected"]:
            assert set(target["parentOverviewIds"]) <= known | planned | {vectors["rootOverviewId"]}, case["id"]
