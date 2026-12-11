"""Parents and ascendants of canonical genres, read from the published graph.

The graph import projects classification and succession edges into `GenreClassificationParent` and the display
parent into `Criteria.parent`; there is no lineage table, so lineage reads use these two. The display parent is one of the graph parents of a graph-bound genre. A genre the graph does not
know yet (created by an admin since the last import) has only its display parent, hence the union.
"""

from collections import defaultdict, deque
from dataclasses import dataclass
from uuid import UUID

from django.db import connections
from django.db.models import QuerySet, UUIDField
from django.db.models.expressions import RawSQL

from grow.genre_graph.models import GenreClassificationParent
from grow.model.criteria.Criteria import Criteria

# Deeper than any real lineage; bounds the recursion should the edges ever form a cycle.
MAX_DEGREE = 64


def _tables(connection) -> dict[str, str]:
    quote = connection.ops.quote_name
    return {
        "criteria": quote(Criteria._meta.db_table),
        "parents": quote(GenreClassificationParent._meta.db_table),
    }


def genre_children(genre_id, *, using: str = "default") -> QuerySet[Criteria]:
    """The canonical genres directly under `genre_id` in the graph or the display tree, sorted by (name, pk).

    Each branch of the id union reads one index (graph parent, display parent), so the cost does
    not grow with the catalogue."""
    connection = connections[using]
    pk = Criteria._meta.pk.get_db_prep_value(genre_id, connection)
    ids = """
        SELECT child_id FROM {parents} WHERE parent_id = %s
        UNION ALL SELECT uuid FROM {criteria} WHERE parent_id = %s
    """.format(**_tables(connection))
    return (
        Criteria.objects.using(using)
        .filter(pk__in=RawSQL(ids, [pk, pk]), user__isnull=True)
        .exclude(genre_graph_id__isnull=False, graph_node__is_active=False)
        .order_by("_name", "pk")
    )


@dataclass(frozen=True)
class GenreLineage:
    ascendants: list[tuple[UUID, str, int]]
    edges: list[tuple[UUID, UUID]]


def genre_lineage(genre_id, *, using: str = "default") -> GenreLineage:
    """Reachable direct (parent, child) pairs and shortest ascendant distances, sharing one statement.

    Each recursion step joins the genres it reached to their parents by index, one edge kind per `kind.n`: graph
    parents and the display parent."""
    connection = connections[using]
    pk = Criteria._meta.pk.get_db_prep_value(genre_id, connection)
    parent = "COALESCE(p.parent_id, CASE WHEN kind.n = 2 THEN c.parent_id END)"
    sql = """
        WITH RECURSIVE up (genre, child, degree) AS (
            SELECT uuid, NULL::uuid, 0 FROM {criteria} WHERE uuid = %s AND user_id IS NULL
            UNION SELECT {parent}, c.uuid, up.degree + 1
            FROM up
            JOIN {criteria} c ON c.uuid = up.genre
            CROSS JOIN (SELECT 1 AS n UNION ALL SELECT 2) kind
            LEFT JOIN {parents} p ON kind.n = 1 AND p.child_id = c.uuid
            WHERE up.degree < %s AND c.user_id IS NULL AND {parent} IS NOT NULL
        )
        SELECT DISTINCT c.uuid, c.name, up.child FROM up JOIN {criteria} c ON c.uuid = up.genre
        WHERE up.child IS NOT NULL AND c.user_id IS NULL
    """.format(parent=parent, **_tables(connection))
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
    """Every ancestor along the display `parent` chain with its distance, nearest first. Serves tags and any criteria
    outside the graph, which have a single parent."""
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


def criteria_subtree_query(criteria_id, *, using: str = "default") -> RawSQL:
    """The criteria and its descendants along the display `parent` chain, as a subquery of uuids. Unlike the graph
    closure, it follows the same single parent as `criteria_ascendants`, so it matches the playlists a reparenting moves."""
    connection = connections[using]
    pk = Criteria._meta.pk.get_db_prep_value(criteria_id, connection)
    criteria = connection.ops.quote_name(Criteria._meta.db_table)
    sql = f"""
        WITH RECURSIVE down (uuid, degree) AS (
            SELECT uuid, 0 FROM {criteria} WHERE uuid = %s
            UNION ALL SELECT c.uuid, down.degree + 1
            FROM down JOIN {criteria} c ON c.parent_id = down.uuid WHERE down.degree < %s
        )
        SELECT uuid FROM down
    """
    return RawSQL(sql, [pk, MAX_DEGREE], output_field=UUIDField())
