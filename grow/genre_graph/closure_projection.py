"""Genre closures between canonical genres, projected from the graph access table when the graph is published."""

from uuid import uuid4

from django.db import connection

from grow.genre_graph.models import CLASSIFICATION_SCOPE, GenreClosure

# Migration 0180 backfills with a frozen copy of this statement.
PROJECT_SQL = """
    INSERT INTO {stage} (ancestor_id, scope, descendant_id)
    SELECT ac.uuid, a.scope, dc.uuid
    FROM the_music_tree_genre_kit_genregraphaccess a
    JOIN the_music_tree_genre_kit_genregraphnode an ON an.id = a.ancestor_id AND an.is_active
    JOIN the_music_tree_genre_kit_genregraphnode dn ON dn.id = a.descendant_id AND dn.is_active
    JOIN grow_criteria ac ON ac.graph_node_id = a.ancestor_id
    JOIN grow_criteria dc ON dc.graph_node_id = a.descendant_id
    WHERE a.dataset_id = %s AND (ac.tree_name = 'global' OR a.scope = 'extended')
"""

# Every genre bound to an active node, with its ancestors along classification and succession, itself included.
# Migration 0230 backfills with a frozen copy of this statement.
CLASSIFICATION_SQL = """
    WITH RECURSIVE reach (descendant, ancestor) AS (
        SELECT c.uuid, c.uuid FROM grow_criteria c
        JOIN the_music_tree_genre_kit_genregraphnode n ON n.id = c.graph_node_id AND n.is_active
        WHERE n.dataset_id = %s
        UNION
        SELECT r.descendant, p.parent_id FROM reach r
        JOIN grow_genre_classification_parent p ON p.child_id = r.ancestor
    )
    INSERT INTO {stage} (ancestor_id, scope, descendant_id)
    SELECT r.ancestor, %s, r.descendant FROM reach r
"""


def project_genre_closures(dataset_key: str) -> None:
    """Replace the closure table by the dataset's access rows between active nodes bound to canonical genres, plus
    the `classification` scope read from the projected classification parents.

    Runs in the publication transaction, once nodes, access rows, and genre bindings are final. A
    descendant without a canonical genre has no row, as in `genre_selections`. Only the scopes the ancestor's tree
    reads are kept (`closure._scopes`): a non-global genre reads the extended scope alone.
    """
    quote = connection.ops.quote_name
    table = quote(GenreClosure._meta.db_table)
    stage = quote(f"grow_genre_closure_stage_{uuid4().hex}")
    with connection.cursor() as cursor:
        cursor.execute(f"""CREATE TEMPORARY TABLE {stage} (
            ancestor_id uuid, scope varchar(16), descendant_id uuid,
            PRIMARY KEY (ancestor_id, scope, descendant_id)
        )""")
        cursor.execute(PROJECT_SQL.format(stage=stage), [dataset_key])
        cursor.execute(CLASSIFICATION_SQL.format(stage=stage), [dataset_key, CLASSIFICATION_SCOPE])
        cursor.execute(f"ANALYZE {stage}")
        cursor.execute(f"""DELETE FROM {table} c WHERE NOT EXISTS (
            SELECT 1 FROM {stage} s WHERE (s.ancestor_id, s.scope, s.descendant_id) =
                (c.ancestor_id, c.scope, c.descendant_id)
        )""")
        cursor.execute(f"""INSERT INTO {table} (ancestor_id, scope, descendant_id)
            SELECT s.ancestor_id, s.scope, s.descendant_id FROM {stage} s WHERE NOT EXISTS (
                SELECT 1 FROM {table} c WHERE (c.ancestor_id, c.scope, c.descendant_id) =
                    (s.ancestor_id, s.scope, s.descendant_id)
            )""")
        cursor.execute(f"DROP TABLE {stage}")
