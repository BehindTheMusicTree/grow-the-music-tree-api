"""Parents and ascendants of canonical genres, read from the published graph.

The graph import projects classification and succession edges into `GenreClassificationParent` and the display
parent into `Criteria.parent`; it does not maintain the legacy lineage table (`CriteriaLineageRel`), so lineage reads
must use these two. The display parent is one of the graph parents of a graph-bound genre. A genre the graph does not
know yet (created by an admin since the last import) has only its display parent and its additional primary parents,
hence the union.
"""

from uuid import UUID

from django.db import connections
from django.db.models import QuerySet
from django.db.models.expressions import RawSQL

from grow.genre_graph.models import GenreClassificationParent
from grow.model.criteria.Criteria import Criteria

# Deeper than any real lineage; bounds the recursion should the edges ever form a cycle.
MAX_DEGREE = 64


def _tables(connection) -> dict[str, str]:
    quote = connection.ops.quote_name
    additional = Criteria._meta.get_field("additional_primary_parents").remote_field.through
    return {
        "criteria": quote(Criteria._meta.db_table),
        "parents": quote(GenreClassificationParent._meta.db_table),
        "additional": quote(additional._meta.db_table),
        "graph_identity": quote(Criteria._meta.get_field("genre_graph_id").column),
    }


def genre_children(genre_id, *, using: str = "default") -> QuerySet[Criteria]:
    """The canonical genres directly under `genre_id` in the graph or the display tree, sorted by (name, pk).

    Each branch of the id union reads one index (graph parent, display parent, additional parent), so the cost does
    not grow with the catalogue."""
    connection = connections[using]
    pk = Criteria._meta.pk.get_db_prep_value(genre_id, connection)
    ids = """
        SELECT child_id FROM {parents} WHERE parent_id = %s
        UNION ALL SELECT uuid FROM {criteria} WHERE parent_id = %s
        UNION ALL SELECT a.from_criteria_id FROM {additional} a
        JOIN {criteria} unbound ON unbound.uuid = a.from_criteria_id
        WHERE a.to_criteria_id = %s AND unbound.{graph_identity} IS NULL
    """.format(**_tables(connection))
    return (
        Criteria.objects.using(using)
        .filter(pk__in=RawSQL(ids, [pk, pk, pk]), user__isnull=True)
        .exclude(genre_graph_id__isnull=False, graph_node__is_active=False)
        .order_by("_name", "pk")
    )


def genre_ascendants(genre_id, *, using: str = "default") -> list[tuple[UUID, str, int]]:
    """Every ascendant of `genre_id` as `(uuid, name, degree)`, degree being its shortest distance, sorted by
    (degree, name, uuid). One statement, whatever the depth.

    Each recursion step joins the genres it reached to their parents by index, one edge kind per `kind.n`: graph
    parents, the display parent, and the additional primary parents of a genre the graph does not know."""
    connection = connections[using]
    pk = Criteria._meta.pk.get_db_prep_value(genre_id, connection)
    parent = "COALESCE(p.parent_id, CASE WHEN kind.n = 2 THEN c.parent_id END, a.to_criteria_id)"
    sql = """
        WITH RECURSIVE up (genre, degree) AS (
            SELECT uuid, 0 FROM {criteria} WHERE uuid = %s
            UNION SELECT {parent}, up.degree + 1
            FROM up
            JOIN {criteria} c ON c.uuid = up.genre
            CROSS JOIN (SELECT 1 AS n UNION ALL SELECT 2 UNION ALL SELECT 3) kind
            LEFT JOIN {parents} p ON kind.n = 1 AND p.child_id = c.uuid
            LEFT JOIN {additional} a ON kind.n = 3 AND c.{graph_identity} IS NULL AND a.from_criteria_id = c.uuid
            WHERE up.degree < %s AND c.user_id IS NULL AND {parent} IS NOT NULL
        )
        SELECT c.uuid, c.name, MIN(up.degree) FROM up JOIN {criteria} c ON c.uuid = up.genre
        WHERE up.degree > 0 AND c.uuid <> %s
        GROUP BY c.uuid, c.name
    """.format(parent=parent, **_tables(connection))
    field = Criteria._meta.pk
    with connection.cursor() as cursor:
        cursor.execute(sql, [pk, MAX_DEGREE, pk])
        rows = [(field.to_python(uuid), name, degree) for uuid, name, degree in cursor.fetchall()]
    return sorted(rows, key=lambda row: (row[2], row[1], str(row[0])))
