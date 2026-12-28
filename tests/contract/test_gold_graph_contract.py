"""Gold → grow reference graph contract: the pinned Gold export satisfies the schema and rules of the installed
`the-music-tree-genre-graph` package, which owns the graph contract. Runs in plain `pytest`, no network or token.

`perf/fixtures/1_genre_graph.json.gz` is the pinned benchmark (see `perf.gold_graph` for the synthetic v9 edges); refresh it (README, "Performance") when the pinned
package moves to a new contract version, so the seed keeps posting what the pipeline posts."""

from the_music_tree_genre_graph import GenreGraph

from grow.genre_graph.cardinality import check_classification_cardinality
from perf.gold_graph import load_graph


def test_pinned_gold_graph_satisfies_the_installed_contract():
    payload = load_graph()
    graph = GenreGraph(payload)

    assert graph.to_payload()["contractVersion"] == payload["contractVersion"]
    check_classification_cardinality(graph, payload)
