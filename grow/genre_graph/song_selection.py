from uuid import UUID

from django.db.models import Case, Count, F, FilteredRelation, Q, When
from django.db.models.functions import Coalesce
from rest_framework.exceptions import ValidationError
from the_music_tree_genre_kit.criteria.selection.coverage import parse_coverage
from the_music_tree_genre_kit.genre_graph.models import GenreGraphAccess, GraphScope
from the_music_tree_genre_kit.genre_graph.storage import effective_attributions

from grow.genre_graph.models import GenreClassificationParent
from grow.genre_graph.selection import require_reference_graph, select_songs, selected_node_ids
from grow.genre_graph.service import DATASET_KEY
from grow.model.criteria.children.genre.Genre import Genre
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


def select_genre_songs(songs, *, genre, coverage, subgenres):
    if genre is None:
        require_reference_graph()
        _reject_genreless_selection(coverage, subgenres)
        return songs.exclude(pk__in=effective_attributions(key=DATASET_KEY).values("track_id"))
    return select_songs(
        songs, genre_id=genre, coverage=parse_coverage(coverage), subgenres=subgenres, use_legacy_size=False
    )


def genre_selection_nodes(*, genre, coverage, subgenres) -> set[int] | None:
    """Node ids a no-artist selection sums from the projection; None is the effective genreless bucket."""
    if genre is None:
        require_reference_graph()
        _reject_genreless_selection(coverage, subgenres)
        return None
    return selected_node_ids(genre_id=genre, coverage=parse_coverage(coverage), subgenres=subgenres)


def song_counts(songs, country):
    return with_region_status(songs, country).aggregate(
        catalogue_count=Count("pk"), playable_count=Count("pk", filter=attemptable(country))
    )


def grouped_song_counts(songs, country):
    """Grouped counts of an artist-scoped queryset (the global read uses the projection, see reader.py)."""
    exact_counts = {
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
    return grouped_rollup(exact_counts)


def grouped_rollup(exact_counts):
    """Roll exact per-node counts up to each genre through its graph access, plus the genreless total."""
    genres = list(
        Genre.objects.filter(user__isnull=True, graph_node__dataset_id=DATASET_KEY, graph_node__is_active=True)
        .order_by("pk")
        .values_list("pk", "graph_node_id", "graph_node__state")
    )
    scopes = {node: GraphScope.RESTRICTED if state == "global" else GraphScope.EXTENDED for _, node, state in genres}
    totals = dict.fromkeys(scopes, (0, 0))
    for ancestor, descendant, scope in GenreGraphAccess.objects.filter(
        dataset_id=DATASET_KEY, scope__in=[GraphScope.RESTRICTED, GraphScope.EXTENDED]
    ).values_list("ancestor_id", "descendant_id", "scope"):
        if scopes.get(ancestor) != scope or descendant not in exact_counts:
            continue
        catalogue, playable = totals[ancestor]
        exact_catalogue, exact_playable = exact_counts[descendant]
        totals[ancestor] = catalogue + exact_catalogue, playable + exact_playable
    genreless_catalogue, genreless_playable = exact_counts.get(None, (0, 0))
    return [
        {"genre_id": genre, "catalogue_count": totals[node][0], "playable_count": totals[node][1]}
        for genre, node, _ in genres
    ] + [{"genre_id": None, "catalogue_count": genreless_catalogue, "playable_count": genreless_playable}]


def genre_tree(revision):
    genres = Genre.objects.filter(user__isnull=True, is_excluded=False).exclude(graph_node__is_active=False)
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
    edges = set(
        GenreClassificationParent.objects.filter(child_id__in=genres, parent_id__in=genres).values_list(
            "parent_id", "child_id"
        )
    )
    for row in nodes.values():
        parent = row.pop("parent_id")
        row["display_parent_id"] = parent if parent in nodes else None
        row["name"] = row.pop("_name")
        if row["display_parent_id"] is not None:
            edges.add((parent, row["uuid"]))
    return {
        "revision": revision,
        "nodes": list(nodes.values()),
        "edges": [{"parent_id": parent, "child_id": child} for parent, child in sorted(edges)],
    }
