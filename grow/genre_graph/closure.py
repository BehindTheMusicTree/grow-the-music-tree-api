"""Genre closures read from the graph's materialized access table, the source song lists already use."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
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
    token: object


_cached: tuple[object, GenreSelections] | None = None

Closure = Mapping[SubgenreScope, frozenset[UUID]]
# Closures of the playlists genre summaries selected so far, under one closure token; replaced, never mutated.
_selected: tuple[object, Mapping[UUID, Closure]] | None = None


def clear_closure_cache() -> None:
    """Drop the process-wide closures, so the next read rebuilds them (cold-cache measurements)."""
    global _cached, _selected
    _cached = None
    _selected = None


@dataclass(frozen=True)
class SelectedClosures:
    """Closures of selected playlists, compared by closure token only.

    Under one closure token the closures of a playlist are fixed: the token changes with any write they read,
    and a writer's uncommitted token is a random uuid no other transaction sees.
    """

    token: object
    by_playlist: Mapping[UUID, Closure] = field(compare=False, hash=False)


def selected_closure_cache() -> tuple[object, Mapping[UUID, Closure]] | None:
    """The cached playlist closures with the closure token they were read under."""
    return _selected


def select_closures(
    token: object,
    playlist_ids: frozenset,
    catalogue_rows: Iterable[tuple[UUID, UUID | None, int, str]],
    rows: Iterable[tuple[UUID, str, UUID]],
) -> SelectedClosures:
    """Cache the closures read for selected playlists under `token`, and return the cache.

    `rows` are the `(playlist, scope, descendant)` closure rows of the selected playlists not cached under `token`;
    `catalogue_rows` are `(playlist, genre, count, tree)` for every genre playlist, read in the same statement.
    """
    global _selected
    current = _selected
    cached: Mapping[UUID, Closure] = current[1] if current is not None and current[0] == token else {}
    missing = {playlist for playlist in playlist_ids if playlist not in cached}
    if missing:
        genres = {playlist: (genre, tree) for playlist, genre, _, tree in catalogue_rows if playlist in missing}
        by_playlist: dict = defaultdict(list)
        for playlist, scope, descendant in rows:
            if playlist in genres:
                by_playlist[playlist].append((genres[playlist][0], scope, descendant))
        added: dict = {}
        for playlist in missing:
            genre, tree = genres.get(playlist, (None, ""))
            # Playlists without a genre have no closure; cache that too, so they never count as missing.
            added[playlist] = (
                MappingProxyType({})
                if genre is None
                else closures_from_access({genre: tree}, by_playlist.get(playlist, ()))[genre]
            )
        cached = MappingProxyType({**cached, **added})
        _selected = token, cached
    return SelectedClosures(token, cached)


def _scopes(tree_name: str) -> tuple[SubgenreScope, ...]:
    return tuple(SubgenreScope) if tree_name == "global" else (SubgenreScope.ALL,)


def closures_from_access(
    trees: Mapping[UUID, str], rows: Iterable[tuple[UUID, str, UUID]]
) -> dict[UUID, dict[SubgenreScope, frozenset[UUID]]]:
    """Genre closures from `(ancestor, scope, descendant)` access rows, which include the node itself.

    A genre with access rows rolls up its descendants; one without (kept genres without an active node) stays
    visible alone. The regional scope also includes the genre, which the expressions scope excludes.
    """
    descendants: dict = defaultdict(lambda: defaultdict(set))
    for ancestor, scope, descendant in rows:
        descendants[ancestor][scope].add(descendant)
    selections = {}
    for pk, tree in trees.items():
        if pk in descendants:
            selections[pk] = {
                scope: frozenset(
                    descendants[pk][LEGACY_SCOPES[scope]] | ({pk} if scope == SubgenreScope.REGIONAL else set())
                )
                for scope in _scopes(tree)
            }
        else:
            selections[pk] = {scope: frozenset({pk}) for scope in _scopes(tree)}
    return selections


def genre_selections(token: object | None = None) -> GenreSelections:
    """The closures of every canonical genre, reloaded only when the genre closure token changes.

    The token is read before the closures: a write committing in between only stores newer closures under
    the stale key, never older ones under the new key. A token read inside a writing transaction is a fresh
    random uuid that no other transaction sees and that a rollback discards with its writes.

    A caller that already read the closure token in its own statement passes it, which saves the read.
    """
    global _cached
    from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion

    if token is None:
        token = GenreTreeVersion.current_closure_token()
    cached = _cached
    if cached is not None and cached[0] == token:
        return cached[1]
    genres = list(
        Genre.objects.filter(user__isnull=True).values_list(
            "pk", "tree_name", "graph_node_id", "criteria_playlist__uuid", "_name"
        )
    )
    trees = {pk: tree for pk, tree, *_ in genres}
    by_node = {node: pk for pk, _, node, *_ in genres if node is not None}
    ancestors: dict = defaultdict(set)
    rows = GenreGraphAccess.objects.filter(
        dataset_id=DATASET_KEY, ancestor__is_active=True, descendant__is_active=True
    ).values_list("ancestor_id", "descendant_id", "scope")
    access = []
    for ancestor_node, descendant_node, scope in rows.iterator():
        ancestor, descendant = by_node.get(ancestor_node), by_node.get(descendant_node)
        if ancestor is None or descendant is None:
            continue
        access.append((ancestor, scope, descendant))
        if scope == GraphScope.EXTENDED:
            ancestors[descendant].add(ancestor)
    selections = closures_from_access(trees, access)
    result = GenreSelections(
        MappingProxyType(trees),
        MappingProxyType(selections),
        MappingProxyType({pk: frozenset(ancestors[pk] | {pk}) for pk in trees}),
        MappingProxyType({pk: playlist for pk, _, _, playlist, *_ in genres if playlist is not None}),
        MappingProxyType({pk: name for pk, _, _, _, name in genres}),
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
