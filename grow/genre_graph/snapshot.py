from functools import wraps

from the_music_tree_genre_kit.genre_graph.storage import graph_read_snapshot


def graph_snapshot(view):
    """Keep all database reads for a response in the same graph snapshot."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        with graph_read_snapshot():
            return view(*args, **kwargs)

    if hasattr(view, "kwargs"):
        # wraps shares the action's kwargs dict; extend_schema mutates it, which would leak schemas across viewsets
        wrapped.kwargs = dict(view.kwargs)
    return wrapped
