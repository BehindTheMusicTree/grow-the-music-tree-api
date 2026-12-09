from rest_framework.decorators import action

from grow.genre_graph.snapshot import graph_snapshot


def test_wrapper_owns_a_copy_of_the_action_kwargs():
    """extend_schema mutates the action kwargs; a shared dict would leak one viewset's schema into another."""

    @action(detail=False, methods=["get"])
    def tree(self, request):
        return None

    wrapped = graph_snapshot(tree)

    assert wrapped.kwargs == tree.kwargs
    assert wrapped.kwargs is not tree.kwargs
