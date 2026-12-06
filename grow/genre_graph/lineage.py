"""Parents and ascendants of canonical genres, read from the published graph.

The graph import projects classification and succession edges into `GenreClassificationParent` and the display
parent into `Criteria.parent`; it does not maintain the legacy lineage table (`CriteriaLineageRel`), so lineage reads
must use these two. The display parent is one of the graph parents of a graph-bound genre. A genre the graph does not
know yet (created by an admin since the last import) has only its display parent and its additional primary parents,
hence the union.
"""

from uuid import UUID

from django.db import connections
from django.db.models import Q, QuerySet

from grow.genre_graph.models import GenreClassificationParent
from grow.model.criteria.Criteria import Criteria

# Deeper than any real lineage; bounds the recursion should the edges ever form a cycle.
MAX_DEGREE = 64


def genre_children(genre_id) -> QuerySet[Criteria]:
    """The canonical genres directly under `genre_id` in the graph or the display tree, sorted by (name, pk)."""
    graph_children = GenreClassificationParent.objects.filter(parent_id=genre_id).values("child_id")
    unbound_children = Q(genre_graph_id__isnull=True, additional_primary_parents=genre_id)
    return (
        Criteria.objects.filter(Q(parent_id=genre_id) | Q(pk__in=graph_children) | unbound_children, user__isnull=True)
        .distinct()
        .exclude(genre_graph_id__isnull=False, graph_node__is_active=False)
        .order_by("_name", "pk")
    )


def genre_ascendants(genre_id, *, using: str = "default") -> list[tuple[UUID, str, int]]:
    """Every ascendant of `genre_id` as `(uuid, name, degree)`, degree being its shortest distance, sorted by
    (degree, name, uuid). One statement, whatever the depth."""
    connection = connections[using]
    quote = connection.ops.quote_name
    criteria = quote(Criteria._meta.db_table)
    parents = quote(GenreClassificationParent._meta.db_table)
    graph_identity = quote(Criteria._meta.get_field("genre_graph_id").column)
    additional = quote(Criteria._meta.get_field("additional_primary_parents").remote_field.through._meta.db_table)
    pk = Criteria._meta.pk.get_db_prep_value(genre_id, connection)
    sql = f"""
        WITH RECURSIVE edge (child, parent) AS (
            SELECT child_id, parent_id FROM {parents}
            UNION SELECT uuid, parent_id FROM {criteria} WHERE parent_id IS NOT NULL AND user_id IS NULL
            UNION SELECT a.from_criteria_id, a.to_criteria_id FROM {additional} a
            JOIN {criteria} child ON child.uuid = a.from_criteria_id
            WHERE child.user_id IS NULL AND child.{graph_identity} IS NULL
        ),
        up (genre, degree) AS (
            SELECT parent, 1 FROM edge WHERE child = %s
            UNION SELECT edge.parent, up.degree + 1 FROM up JOIN edge ON edge.child = up.genre
            WHERE up.degree < %s
        )
        SELECT c.uuid, c.name, MIN(up.degree) FROM up JOIN {criteria} c ON c.uuid = up.genre
        WHERE c.uuid <> %s
        GROUP BY c.uuid, c.name
    """
    field = Criteria._meta.pk
    with connection.cursor() as cursor:
        cursor.execute(sql, [pk, MAX_DEGREE, pk])
        rows = [(field.to_python(uuid), name, degree) for uuid, name, degree in cursor.fetchall()]
    return sorted(rows, key=lambda row: (row[2], row[1], str(row[0])))
