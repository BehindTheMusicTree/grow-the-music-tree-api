"""Genre closures read from the graph's materialized access table, the source song lists already use."""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from uuid import UUID

from django.db import connections
from django.db.models import Case, F, JSONField, UUIDField, Value, When
from django.db.models.expressions import RawSQL
from the_music_tree_genre_kit.genre_graph.models import (
    GenreGraphAccess,
    GenreGraphDataset,
    GenreGraphNode,
    GraphScope,
)
from the_music_tree_genre_kit.genre_graph.storage import load_stored_graph

from grow.genre_graph.service import DATASET_KEY
from grow.genre_music.selection import SubgenreScope
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.Criteria import Criteria

# The legacy regional scope also includes the selected genre, which the expressions scope excludes.
LEGACY_SCOPES = {
    SubgenreScope.GLOBAL: GraphScope.RESTRICTED,
    SubgenreScope.REGIONAL: GraphScope.EXPRESSIONS,
    SubgenreScope.ALL: GraphScope.EXTENDED,
}


@dataclass(frozen=True, eq=False)
class GenreSelections:
    """Reference genre closures; shared across requests, so never mutate it."""

    tree_names: Mapping[UUID, str]
    selections: Mapping[UUID, Mapping[SubgenreScope, frozenset[UUID]]]
    ancestors: Mapping[UUID, frozenset[UUID]]
    playlists: Mapping[UUID, UUID]
    names: Mapping[UUID, str]
    identities: Mapping[str, UUID]
    node_ids: Mapping[UUID, str]
    token: object


_cached: tuple[object, GenreSelections] | None = None


def clear_closure_cache() -> None:
    """Drop the process-wide closures and parents, so the next read rebuilds them (cold-cache measurements)."""
    global _cached, _parents
    _cached = _parents = None


def _scopes(tree_name: str) -> tuple[SubgenreScope, ...]:
    return tuple(SubgenreScope) if tree_name == "global" else (SubgenreScope.ALL,)


def genre_selections(token: object | None = None) -> GenreSelections:
    """The closures of every canonical genre, reloaded only when the genre tree version token changes.

    The token is read before the closures: a write committing in between only stores newer closures under
    the stale key, never older ones under the new key. A token read inside a writing transaction is a fresh
    random uuid that no other transaction sees and that a rollback discards with its writes.

    A caller that already read the token in its own statement passes it, which saves the read.
    """
    global _cached
    from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion

    if token is None:
        token = GenreTreeVersion.current_token()
    cached = _cached
    if cached is not None and cached[0] == token:
        return cached[1]
    genres = list(
        Genre.objects.filter(user__isnull=True).values_list(
            "pk", "tree_name", "graph_node_id", "criteria_playlist__uuid", "_name", "semantic_identity"
        )
    )
    trees = {pk: tree for pk, tree, *_ in genres}
    by_node = {node: pk for pk, _, node, *_ in genres if node is not None}
    descendants: dict = defaultdict(lambda: defaultdict(set))
    ancestors: dict = defaultdict(set)
    rows = GenreGraphAccess.objects.filter(
        dataset_id=DATASET_KEY, ancestor__is_active=True, descendant__is_active=True
    ).values_list("ancestor_id", "descendant_id", "scope")
    for ancestor_node, descendant_node, scope in rows.iterator():
        ancestor, descendant = by_node.get(ancestor_node), by_node.get(descendant_node)
        if ancestor is None or descendant is None:
            continue
        descendants[ancestor][scope].add(descendant)
        if scope == GraphScope.EXTENDED:
            ancestors[descendant].add(ancestor)
    active = {pk for pk, _, node, *_ in genres if node is not None} & descendants.keys()
    selections = {}
    for pk, tree in trees.items():
        if pk in active:
            selections[pk] = {
                scope: frozenset(
                    descendants[pk][LEGACY_SCOPES[scope]] | ({pk} if scope == SubgenreScope.REGIONAL else set())
                )
                for scope in _scopes(tree)
            }
        else:
            # Kept genres without an active node stay visible, without roll-up.
            selections[pk] = {scope: frozenset({pk}) for scope in _scopes(tree)}
            ancestors.setdefault(pk, {pk})
    result = GenreSelections(
        MappingProxyType(trees),
        MappingProxyType(selections),
        MappingProxyType({pk: frozenset(ancestors[pk] | {pk}) for pk in trees}),
        MappingProxyType({pk: playlist for pk, _, _, playlist, *_ in genres if playlist is not None}),
        MappingProxyType({pk: name for pk, _, _, _, name, _ in genres}),
        MappingProxyType({identity: pk for pk, *_, identity in genres if identity is not None}),
        MappingProxyType({pk: identity for pk, *_, identity in genres if identity is not None}),
        token,
    )
    _cached = token, result
    return result


def selected_genres_query(genre_id, scope: SubgenreScope, *, using: str) -> RawSQL:
    """An uncorrelated genre-only closure, usable inside a membership-bounded song lookup."""
    if not isinstance(scope, SubgenreScope):
        raise ValueError("Invalid subgenre scope")
    connection = connections[using]
    quote = connection.ops.quote_name
    criteria = quote(Criteria._meta.db_table)
    access = quote(GenreGraphAccess._meta.db_table)
    pk = Criteria._meta.pk.get_db_prep_value(genre_id, connection)
    # A genre without an active graph node selects only itself; the regional scope also includes the genre.
    union = "UNION SELECT %s" if scope == SubgenreScope.REGIONAL else ""
    params = [DATASET_KEY, LEGACY_SCOPES[scope].value, pk]
    if union:
        params.append(pk)
    sql = f"""
        SELECT c.uuid FROM {criteria} c JOIN {access} a ON a.descendant_id = c.graph_node_id
        WHERE a.dataset_id = %s AND a.scope = %s
        AND a.ancestor_id = (SELECT graph_node_id FROM {criteria} WHERE uuid = %s)
        {union}
    """
    if scope != SubgenreScope.REGIONAL:
        node = quote(GenreGraphNode._meta.db_table)
        sql += f""" UNION SELECT %s WHERE NOT EXISTS (
            SELECT 1 FROM {criteria} c JOIN {node} n ON n.id = c.graph_node_id WHERE c.uuid = %s AND n.is_active
        )"""
        params += [pk, pk]
    return RawSQL(sql, params, output_field=UUIDField())


def genre_and_ancestors_query(genre_id, *, using: str) -> RawSQL:
    """The genre and its graph ancestors: the genres whose playlists hold its songs, as in the song import merge."""
    connection = connections[using]
    quote = connection.ops.quote_name
    criteria = quote(Criteria._meta.db_table)
    access = quote(GenreGraphAccess._meta.db_table)
    pk = Criteria._meta.pk.get_db_prep_value(genre_id, connection)
    sql = f"""
        SELECT c.uuid FROM {criteria} c JOIN {access} a ON a.ancestor_id = c.graph_node_id
        WHERE a.dataset_id = %s AND a.scope = %s
        AND a.descendant_id = (SELECT graph_node_id FROM {criteria} WHERE uuid = %s)
        UNION SELECT %s
    """
    return RawSQL(sql, [DATASET_KEY, GraphScope.EXTENDED.value, pk, pk], output_field=UUIDField())


# (genre tree token it was last checked at, graph revision, parents)
_parents: tuple[object, object, Mapping[str, tuple[str, ...]]] | None = None


def _graph_parents(token: object) -> Mapping[str, tuple[str, ...]]:
    """Classification parent node ids of every node, reloaded only when the published graph revision changes.

    The revision is read once per genre tree token, not per call: a song write bumps the token but never the
    graph, so it costs one small query instead of reparsing the payload. The access table holds closures only,
    so direct parents come from the payload's classification relations.
    """
    global _parents
    cached = _parents
    if cached is not None and cached[0] == token:
        return cached[2]
    # One query: the payload comes back only when the revision differs from the cached one, so a song write
    # (new token, same graph) never refetches it.
    known = cached[1] if cached is not None else None
    row = (
        GenreGraphDataset.objects.filter(pk=DATASET_KEY)
        .annotate(
            changed_payload=Case(
                When(revision=known, then=Value(None, output_field=JSONField())),
                default=F("payload"),
                output_field=JSONField(),
            )
        )
        .values_list("revision", "changed_payload")
        .first()
    )
    revision, payload = row if row is not None else (None, None)
    if cached is not None and cached[1] == revision:
        _parents = token, revision, cached[2]
        return cached[2]
    # Without a published graph no genre has a node, as in genre_selections.
    parents: dict[str, list[str]] = defaultdict(list)
    if payload is not None:
        for relation in payload["relations"]:
            if relation["type"] == "classification":
                parents[relation["childId"]].append(relation["parentId"])
    result = MappingProxyType({node: tuple(values) for node, values in parents.items()})
    _parents = token, revision, result
    return result


def serialized_parents(selections: GenreSelections, genre_id: UUID) -> list[dict]:
    """The genre's classification parents in the `primary_parents` shape of criteria representations, by name."""
    identities, names = selections.identities, selections.names
    node = selections.node_ids.get(genre_id)
    if node is None:
        return []
    parents = {identities[p] for p in _graph_parents(selections.token).get(node, ()) if p in identities}
    return [{"uuid": pk, "name": names[pk]} for pk in sorted(parents, key=lambda pk: (names[pk], pk))]
