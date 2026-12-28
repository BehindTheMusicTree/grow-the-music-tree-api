"""Classification parents and roots of canonical genres, projected from the graph payload when it is published."""

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from django.db.models import CharField, Value
from django.db.models.functions import Cast

from grow.genre_graph.models import (
    CLASSIFICATION_SCOPE,
    ClassificationEdgeType,
    GenreClassificationParent,
    GenreClassificationRoot,
    GenreClosure,
)
from grow.genre_graph.projection_rows import sync_projection
from grow.genre_graph.roots import declared_root_ids
from grow.model.criteria.Criteria import Criteria


def project_classification_parents(payload: dict) -> None:
    """Replace the parent and root tables by the payload's classification and succession relations and declared roots
    between canonical genres.

    Succession parents (a predecessor overview under its successor) are listed so navigation keeps the chain. The
    graph does not treat them as containment, but access and selection still climb them. genre-graph refuses a pair
    declared both ways.

    Runs in the publication transaction, once the genres carry their `genre_graph_id`.
    """
    identities = dict(Criteria.objects.filter(genre_graph_id__isnull=False).values_list("genre_graph_id", "pk"))
    edges = {
        (identities[relation["childId"]], identities[relation["parentId"]]): relation["type"]
        for relation in payload["relations"]
        if relation["type"] in ClassificationEdgeType.values
        and relation["childId"] in identities
        and relation["parentId"] in identities
    }
    sync_projection(
        GenreClassificationParent.objects,
        (
            GenreClassificationParent(child_id=child, parent_id=parent, type=edge_type)
            for (child, parent), edge_type in sorted(edges.items(), key=str)
        ),
        key=("child_id", "parent_id"),
        fields=("type",),
    )
    sync_projection(
        GenreClassificationRoot.objects,
        (
            GenreClassificationRoot(genre_id=identities[identity])
            for identity in sorted(declared_root_ids(payload))
            if identity in identities
        ),
        key=("genre_id",),
    )


@dataclass(frozen=True)
class ClassificationLinks:
    """What each genre's classification looks like, keyed by genre pk, parents sorted by (name, pk).

    `parents` carry the edge type, `primary_parents` are the same genres in the shape of the deprecated field, and
    `roots` holds only the genres with exactly one root: the others have none.
    """

    parents: dict[UUID, list[dict]]
    primary_parents: dict[UUID, list[dict]]
    roots: dict[UUID, dict]

    def update(self, other: ClassificationLinks) -> None:
        self.parents.update(other.parents)
        self.primary_parents.update(other.primary_parents)
        self.roots.update(other.roots)

    @classmethod
    def empty(cls) -> ClassificationLinks:
        return cls({}, {}, {})


def parent_rows(queryset):
    """Rows `(child, parent name, parent, edge type)` of a parent queryset, the columns `classification_links`
    and the summary statement read."""
    return queryset.annotate(parent_name=Cast("parent___name", CharField()))


def root_closures():
    """The closures of the declared roots: the unique index of the closures leads with the root."""
    return GenreClosure.objects.filter(
        scope=CLASSIFICATION_SCOPE,
        ancestor_id__in=GenreClassificationRoot.objects.values("genre_id"),
    )


def root_rows(criteria_ids=None):
    """Rows `(genre, root name, root)` of the closures of the declared roots, for `criteria_ids` (every genre when
    None)."""
    queryset = root_closures()
    if criteria_ids is not None:
        queryset = queryset.filter(descendant_id__in=criteria_ids)
    return queryset.annotate(root_name=Cast("ancestor___name", CharField()))


def unique_roots(pairs: Iterable[tuple[UUID, UUID]]) -> dict[UUID, UUID]:
    """The root of each genre reached by exactly one, from `(genre, root)` pairs."""
    reached: dict[UUID, set[UUID]] = {}
    for genre, root in pairs:
        reached.setdefault(genre, set()).add(root)
    # A declared root is its own root, whatever else reaches it.
    return {
        genre: genre if genre in roots else next(iter(roots))
        for genre, roots in reached.items()
        if genre in roots or len(roots) == 1
    }


def build_links(parents: Iterable[tuple], roots: Iterable[tuple]) -> ClassificationLinks:
    """`parents` are `(child, parent name, parent, type)` rows, `roots` `(genre, root name, root)` rows."""
    typed: dict[UUID, list[dict]] = {}
    for child, name, parent, edge_type in sorted(parents, key=lambda row: (row[1], row[2])):
        typed.setdefault(child, []).append({"uuid": parent, "name": name, "type": edge_type})
    pairs, names = [], {}
    for genre, name, root in roots:
        pairs.append((genre, root))
        names[root] = name
    unique = {genre: {"uuid": root, "name": names[root]} for genre, root in unique_roots(pairs).items()}
    return ClassificationLinks(
        typed,
        {child: [{"uuid": p["uuid"], "name": p["name"]} for p in links] for child, links in typed.items()},
        unique,
    )


def classification_links(child_ids: Iterable[UUID] | None = None) -> ClassificationLinks:
    """The classification of `child_ids` (every genre when None), read in one statement."""
    ids = None if child_ids is None else list(child_ids)
    parents = GenreClassificationParent.objects.all()
    if ids is not None:
        parents = parents.filter(child_id__in=ids)
    parent_query = (
        parent_rows(parents).annotate(kind=Value(0)).values_list("kind", "child_id", "parent_name", "parent_id", "type")
    )
    root_query = (
        root_rows(ids)
        .annotate(kind=Value(1), edge=Value("", output_field=CharField()))
        .values_list("kind", "descendant_id", "root_name", "ancestor_id", "edge")
    )
    links: tuple[list, list] = [], []
    for kind, *row in parent_query.union(root_query, all=True):
        links[kind].append(row)
    return build_links(links[0], [(genre, name, root) for genre, name, root, _ in links[1]])


def primary_parents() -> dict[UUID, list[dict]]:
    """The parents of every genre in the shape of the deprecated field, without reading the closures of the roots."""
    rows = parent_rows(GenreClassificationParent.objects.all())
    return build_links(rows.values_list("child_id", "parent_name", "parent_id", "type"), []).primary_parents


def classification_ids() -> tuple[list[tuple[UUID, UUID, str]], dict[UUID, UUID]]:
    """Every `(parent, child, type)` edge and the unique root of each genre, by id and in one statement: the genre tree
    serves thousands of both and names neither."""
    parents = GenreClassificationParent.objects.values_list("child_id", "parent_id", "type")
    # No edge has an empty type: it marks the `(genre, root)` rows.
    roots = (
        root_closures()
        .annotate(edge=Value("", output_field=CharField()))
        .values_list("descendant_id", "ancestor_id", "edge")
    )
    edges, root_pairs = [], []
    for genre, other, edge_type in parents.union(roots, all=True):
        if edge_type:
            edges.append((other, genre, edge_type))
        else:
            root_pairs.append((genre, other))
    return edges, unique_roots(root_pairs)
