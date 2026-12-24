from uuid import UUID

from django.db import connection
from django.db.models import Case, Count, F, FilteredRelation, Q, When
from django.db.models.functions import Coalesce
from rest_framework.exceptions import ValidationError
from the_music_tree_genre_kit.criteria.selection.coverage import parse_coverage
from the_music_tree_genre_kit.genre_graph.models import GenreGraphAccess, GenreGraphNode, GraphScope
from the_music_tree_genre_kit.genre_graph.storage import effective_attributions

from grow.genre_graph.parents import classification_links
from grow.genre_graph.selection import require_reference_graph, select_songs, selected_node_ids
from grow.genre_graph.service import DATASET_KEY
from grow.genre_selection_counts.reader import GenreSelectionCountsUnavailable, projected_selection_counts
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.Criteria import Criteria
from grow.youtube_regions import attemptable, with_region_status

GENRELESS = "genreless"


def parse_genre(value: str) -> UUID | None:
    if value == GENRELESS:
        return None
    try:
        return UUID(value)
    except ValueError:
        raise ValidationError({"genre": "Must be a genre UUID or genreless."}) from None


def _reject_genreless_selection(coverage, subgenres):
    if coverage is not None:
        raise ValidationError({"coverage": "Genreless has no coverage selection."})
    if subgenres is not None:
        raise ValidationError({"subgenres": "Genreless has no subgenres."})


def select_genre_songs(songs, *, genre, coverage, subgenres, pk_page: bool = False):
    if genre is None:
        require_reference_graph()
        _reject_genreless_selection(coverage, subgenres)
        return songs.exclude(pk__in=effective_attributions(key=DATASET_KEY).values("track_id"))
    return select_songs(
        songs,
        genre_id=genre,
        coverage=parse_coverage(coverage),
        subgenres=subgenres,
        use_legacy_size=False,
        pk_page=pk_page,
    )


def genre_selection_nodes(*, genre, coverage, subgenres) -> set[int] | None:
    """Node ids a no-artist selection sums from the projection; None is the effective genreless bucket.

    The caller validates the reference graph first (the view's `_selection_count_query`).
    """
    if genre is None:
        _reject_genreless_selection(coverage, subgenres)
        return None
    return selected_node_ids(genre_id=genre, coverage=parse_coverage(coverage), subgenres=subgenres)


# Beyond this many playable predecessors of a `from` anchor the total is left to the live count: the scan is bounded.
PLAYBACK_PREDECESSOR_CAP = 1024


def playback_total(songs, *, genre: UUID, coverage, subgenres, country, anchor: UUID | None) -> int | None:
    """Playable total of a genre selection from the projection, minus the playable rows before `anchor` (pk order).

    None when the projection is unavailable or the predecessors exceed the cap: the caller then counts live.
    Call inside the graph read snapshot.
    """
    nodes = genre_selection_nodes(genre=genre, coverage=coverage, subgenres=subgenres)
    try:
        _, playable = projected_selection_counts(node_ids=nodes, country=country)
    except GenreSelectionCountsUnavailable:
        return None
    if anchor is None:
        return playable
    predecessors = list(
        with_region_status(
            select_genre_songs(
                songs.filter(pk__lt=anchor), genre=genre, coverage=coverage, subgenres=subgenres, pk_page=True
            ),
            country,
        )
        .filter(attemptable(country))
        .order_by("pk")
        .values_list("pk", flat=True)[: PLAYBACK_PREDECESSOR_CAP + 1]
    )
    if len(predecessors) > PLAYBACK_PREDECESSOR_CAP:
        return None
    remaining = playable - len(predecessors)
    # The anchor itself is playable and counted in the remainder, so an anchored remainder is at least 1. Any smaller
    # value means the projection disagrees with the rows: the live count is the exact answer.
    minimum = 0 if anchor is None else 1
    return remaining if remaining >= minimum else None


def song_counts(songs, country):
    return with_region_status(songs, country).aggregate(
        catalogue_count=Count("pk"), playable_count=Count("pk", filter=attemptable(country))
    )


def exact_song_counts(songs, country) -> dict[int | None, tuple[int, int]]:
    """Exact (catalogue, playable) per effective node of a queryset: the live fallback of the artist read (#857)."""
    return {
        node: (catalogue, playable)
        for node, catalogue, playable in with_region_status(songs, country)
        .order_by()
        .alias(
            reference_attribution=FilteredRelation(
                "graph_attributions", condition=Q(graph_attributions__dataset_id=DATASET_KEY)
            )
        )
        .annotate(
            effective_node=Case(
                When(reference_attribution__node__is_active=True, then=F("reference_attribution__node_id"))
            )
        )
        .values("effective_node")
        .annotate(catalogue_count=Count("pk"), playable_count=Count("pk", filter=attemptable(country)))
        .values_list("effective_node", "catalogue_count", "playable_count")
    }


# The closure join runs in the database (#845): the Python loop over every access row cost ~0.3 s per global read.
# A genre's scope follows its own node state (global: restricted, otherwise extended), and the access row includes
# the node itself, so every genre also counts its own exact bucket.
ROLLUP_QUERY = f"""
WITH exact AS (
    SELECT node_id, catalogue, playable
    FROM unnest(%(nodes)s::bigint[], %(catalogue)s::bigint[], %(playable)s::bigint[])
        AS e(node_id, catalogue, playable)
), totals AS (
    SELECT access.ancestor_id,
           sum(exact.catalogue) AS catalogue,
           sum(exact.playable) AS playable
    FROM exact
    JOIN {GenreGraphAccess._meta.db_table} access
        ON access.dataset_id = %(dataset)s AND access.descendant_id = exact.node_id
    JOIN {GenreGraphNode._meta.db_table} ancestor ON ancestor.id = access.ancestor_id
    WHERE access.scope = CASE WHEN ancestor.state = 'global' THEN %(restricted)s ELSE %(extended)s END
    GROUP BY access.ancestor_id
)
SELECT genre.{Genre._meta.pk.column}, coalesce(totals.catalogue, 0), coalesce(totals.playable, 0)
FROM {Genre._meta.db_table} genre
JOIN {Criteria._meta.db_table} criteria ON criteria.{Criteria._meta.pk.column} = genre.{Genre._meta.pk.column}
JOIN {GenreGraphNode._meta.db_table} node
    ON node.id = criteria.graph_node_id AND node.dataset_id = %(dataset)s AND node.is_active
LEFT JOIN totals ON totals.ancestor_id = node.id
ORDER BY genre.{Genre._meta.pk.column}
"""


def grouped_rollup(exact_counts):
    """Roll exact per-node counts up to each genre through its graph access, plus the genreless total."""
    buckets = [(node, *counts) for node, counts in exact_counts.items() if node is not None]
    with connection.cursor() as cursor:
        cursor.execute(
            ROLLUP_QUERY,
            {
                "nodes": [node for node, _, _ in buckets],
                "catalogue": [catalogue for _, catalogue, _ in buckets],
                "playable": [playable for _, _, playable in buckets],
                "dataset": DATASET_KEY,
                "restricted": GraphScope.RESTRICTED.value,
                "extended": GraphScope.EXTENDED.value,
            },
        )
        rows = cursor.fetchall()
    genreless_catalogue, genreless_playable = exact_counts.get(None, (0, 0))
    return [
        {"genre_id": genre, "catalogue_count": int(catalogue), "playable_count": int(playable)}
        for genre, catalogue, playable in rows
    ] + [{"genre_id": None, "catalogue_count": genreless_catalogue, "playable_count": genreless_playable}]


def genre_tree(revision):
    genres = Genre.objects.filter(is_excluded=False).exclude(graph_node__is_active=False)
    rows = (
        genres.annotate(views_count=Coalesce(F("criteria_playlist__views_count"), 0))
        .order_by("pk")
        .values(
            "uuid",
            "_name",
            "tree_name",
            "parent_id",
            "root_id",
            "scene",
            "is_unaccepted_root",
            "tmt_id",
            "side",
            "is_umbrella",
            "wikidata_id",
            "views_count",
        )
    )
    nodes = {row["uuid"]: row for row in rows}
    links = classification_links()
    edges: dict[tuple, str | None] = {
        (parent["uuid"], child): parent["type"]
        for child, parents in links.parents.items()
        if child in nodes
        for parent in parents
        if parent["uuid"] in nodes
    }
    for row in nodes.values():
        parent = row.pop("parent_id")
        row["display_parent_id"] = parent if parent in nodes else None
        row["name"] = row.pop("_name")
        root = links.roots.get(row["uuid"])
        row["classification_root_id"] = root["uuid"] if root and root["uuid"] in nodes else None
        # An edge of the display tree alone has no type: the published graph does not classify the genre under it.
        if row["display_parent_id"] is not None:
            edges.setdefault((parent, row["uuid"]), None)
    return {
        "revision": revision,
        "nodes": list(nodes.values()),
        "edges": [
            {"parent_id": parent, "child_id": child, "type": edge_type}
            for (parent, child), edge_type in sorted(edges.items(), key=lambda item: item[0])
        ],
    }
