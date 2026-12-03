"""Genre closures between canonical genres, projected from the graph access table when the graph is published."""

from django.db import connection

from grow.genre_graph.models import GenreClosure

# Migration 0180 backfills with a frozen copy of this statement.
PROJECT_SQL = """
    INSERT INTO grow_genre_closure (playlist_id, ancestor_id, scope, descendant_id)
    SELECT cp.playlist_id, ac.uuid, a.scope, dc.uuid
    FROM the_music_tree_genre_kit_genregraphaccess a
    JOIN the_music_tree_genre_kit_genregraphnode an ON an.id = a.ancestor_id AND an.is_active
    JOIN the_music_tree_genre_kit_genregraphnode dn ON dn.id = a.descendant_id AND dn.is_active
    JOIN grow_criteria ac ON ac.graph_node_id = a.ancestor_id AND ac.user_id IS NULL
    JOIN grow_criteria_playlist cp ON cp.criteria_id = ac.uuid
    JOIN grow_criteria dc ON dc.graph_node_id = a.descendant_id AND dc.user_id IS NULL
    WHERE a.dataset_id = %s AND (ac.tree_name = 'global' OR a.scope = 'extended')
"""


def project_genre_closures(dataset_key: str) -> None:
    """Replace the closure table by the dataset's access rows between active nodes bound to canonical genres.

    Runs in the publication transaction, once nodes, access rows, genre bindings and genre playlists are final. A
    descendant without a canonical genre has no row, as in `genre_selections`. Only the scopes the ancestor's tree
    reads are kept (`closure._scopes`): a non-global genre reads the extended scope alone.
    """
    GenreClosure.objects.all().delete()
    with connection.cursor() as cursor:
        cursor.execute(PROJECT_SQL, [dataset_key])
