"""Parents and ascendants of canonical genres, read from the published graph.

The graph import projects classification and succession edges into `GenreClassificationParent`; there is no lineage
table, so lineage reads walk it. Tags have no graph: `criteria_ascendants` follows their `Criteria.parent` chain.
"""

from collections import defaultdict, deque
from dataclasses import dataclass
from uuid import UUID

from django.db import connections
from django.db.models import QuerySet

from grow.genre_graph.models import GenreClassificationParent
from grow.model.criteria.Criteria import Criteria

# Deeper than any real lineage; bounds the recursion should the edges ever form a cycle.
MAX_DEGREE = 64


def genre_children(genre_id, *, using: str = "default") -> QuerySet[Criteria]:
    """The canonical genres directly under `genre_id` in the graph, sorted by (name, pk)."""
    children = GenreClassificationParent.objects.filter(parent_id=genre_id).values("child_id")
    return (
        Criteria.objects.using(using)
        .filter(pk__in=children)
        .exclude(genre_graph_id__isnull=False, graph_node__is_active=False)
        .order_by("_name", "pk")
    )


@dataclass(frozen=True)
class GenreLineage:
    ascendants: list[tuple[UUID, str, int]]
    edges: list[tuple[UUID, UUID]]


def genre_lineage(genre_id, *, using: str = "default") -> GenreLineage:
    """Reachable direct (parent, child) pairs and shortest ascendant distances, sharing one statement.

    Each recursion step joins the genres it reached to their parents by index."""
    connection = connections[using]
    pk = Criteria._meta.pk.get_db_prep_value(genre_id, connection)
    criteria = connection.ops.quote_name(Criteria._meta.db_table)
    parents_table = connection.ops.quote_name(GenreClassificationParent._meta.db_table)
    sql = f"""
        WITH RECURSIVE up (genre, child, degree) AS (
            SELECT uuid, NULL::uuid, 0 FROM {criteria} WHERE uuid = %s
            UNION SELECT p.parent_id, p.child_id, up.degree + 1
            FROM up JOIN {parents_table} p ON p.child_id = up.genre
            WHERE up.degree < %s
        )
        SELECT DISTINCT c.uuid, c.name, up.child FROM up JOIN {criteria} c ON c.uuid = up.genre
        WHERE up.child IS NOT NULL
    """
    field = Criteria._meta.pk
    names: dict[UUID, str] = {}
    parents: dict[UUID, list[UUID]] = defaultdict(list)
    edges: list[tuple[UUID, UUID]] = []
    with connection.cursor() as cursor:
        cursor.execute(sql, [pk, MAX_DEGREE])
        for parent_id, name, child_id in cursor.fetchall():
            parent_uuid, child_uuid = field.to_python(parent_id), field.to_python(child_id)
            names[parent_uuid] = name
            parents[child_uuid].append(parent_uuid)
            edges.append((parent_uuid, child_uuid))

    current = field.to_python(genre_id)
    distances = {current: 0}
    pending = deque([current])
    while pending:
        child = pending.popleft()
        for ancestor in parents[child]:
            if ancestor not in distances:
                distances[ancestor] = distances[child] + 1
                pending.append(ancestor)

    ascendants = [(uuid, names[uuid], degree) for uuid, degree in distances.items() if uuid != current]
    return GenreLineage(sorted(ascendants, key=lambda row: (row[2], row[1], str(row[0]))), sorted(edges))


def genre_ascendants(genre_id, *, using: str = "default") -> list[tuple[UUID, str, int]]:
    return genre_lineage(genre_id, using=using).ascendants


def criteria_ascendants(criteria_id, *, using: str = "default") -> list[tuple[UUID, str, int]]:
    """Every ancestor along the `parent` chain with its distance, nearest first. Serves tags, which have a single
    parent."""
    connection = connections[using]
    pk = Criteria._meta.pk.get_db_prep_value(criteria_id, connection)
    criteria = connection.ops.quote_name(Criteria._meta.db_table)
    sql = f"""
        WITH RECURSIVE up (uuid, parent_id, degree) AS (
            SELECT uuid, parent_id, 0 FROM {criteria} WHERE uuid = %s
            UNION ALL SELECT c.uuid, c.parent_id, up.degree + 1
            FROM up JOIN {criteria} c ON c.uuid = up.parent_id WHERE up.degree < %s
        )
        SELECT c.uuid, c.name, up.degree FROM up JOIN {criteria} c ON c.uuid = up.uuid WHERE up.degree > 0
        ORDER BY up.degree
    """
    field = Criteria._meta.pk
    with connection.cursor() as cursor:
        cursor.execute(sql, [pk, MAX_DEGREE])
        return [(field.to_python(uuid), name, degree) for uuid, name, degree in cursor.fetchall()]
