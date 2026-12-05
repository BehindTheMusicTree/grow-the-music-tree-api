from django.contrib.postgres.expressions import ArraySubquery
from django.db import connection
from django.db.models import BooleanField, F, Func, QuerySet, Sum
from django.db.models.functions import Coalesce
from rest_framework.exceptions import ValidationError
from the_music_tree_genre_graph import GraphValidationError
from the_music_tree_genre_kit.criteria.selection.coverage import CriteriaCoverage
from the_music_tree_genre_kit.genre_graph.models import GenreGraphAccess, GraphScope
from the_music_tree_genre_kit.genre_graph.storage import effective_attributions, select_tracks, selected_attributions

from grow.genre_graph.service import DATASET_KEY, reference_dataset
from grow.genre_music.selection import SubgenreScope, parse_subgenres
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.playlist.GenreCatalogueCount import GenreCatalogueCount

_LEGACY_SCOPES = {
    SubgenreScope.GLOBAL: GraphScope.RESTRICTED,
    SubgenreScope.REGIONAL: GraphScope.EXPRESSIONS,
    SubgenreScope.ALL: GraphScope.EXTENDED,
}

# Below this many songs, a selection is cheaper as a materialized id array than as a semi-join:
# the planner otherwise scans the whole song table for a small genre (#728).
SMALL_SELECTION_MAX_SONGS = 100_000


class _InIdArray(Func):
    """``<pk> = ANY(ARRAY(<subquery>))``: the planner fetches the ids first, then probes the song table."""

    arg_joiner = " = ANY("
    template = "(%(expressions)s))"
    output_field = BooleanField()


def _selection_size(node, scope: GraphScope, include_descendants: bool) -> int:
    """Songs counted on the canonical genres of the selected nodes (one query)."""
    if not include_descendants and scope == GraphScope.EXPRESSIONS:
        return 0
    if include_descendants:
        nodes = GenreGraphAccess.objects.filter(dataset_id=node.dataset_id, ancestor_id=node.pk, scope=scope).values(
            "descendant_id"
        )
        genres = Genre.objects.filter(user__isnull=True, graph_node__is_active=True, graph_node_id__in=nodes)
    else:
        genres = Genre.objects.filter(user__isnull=True, graph_node__is_active=True, graph_node_id=node.pk)
    total = GenreCatalogueCount.objects.filter(genre_id__in=genres.values("pk")).aggregate(
        total=Coalesce(Sum("tracks_count"), 0)
    )["total"]
    return total


def _select(songs: QuerySet, *, node, scope=GraphScope.EXTENDED, include_descendants=True) -> QuerySet:
    size = _selection_size(node, GraphScope(scope), include_descendants)
    if connection.vendor != "postgresql" or size > SMALL_SELECTION_MAX_SONGS:
        return select_tracks(songs, node=node, scope=scope, include_descendants=include_descendants)
    attributions = selected_attributions(node=node, scope=scope, include_descendants=include_descendants)
    return songs.filter(_InIdArray(F("pk"), ArraySubquery(attributions.values("track_id"))))


def require_reference_graph() -> None:
    try:
        reference_dataset()
    except GraphValidationError as error:
        raise ValidationError({"graph": str(error)}) from error


def attributed_songs(songs: QuerySet) -> QuerySet:
    require_reference_graph()
    return songs.filter(pk__in=effective_attributions(key=DATASET_KEY).values("track_id"))


def select_songs(songs: QuerySet, *, genre_id, coverage: CriteriaCoverage, subgenres=None) -> QuerySet:
    require_reference_graph()
    try:
        genre = Genre.objects.select_related("graph_node").get(pk=genre_id, user__isnull=True)
    except Genre.DoesNotExist:
        return songs.none()
    node = genre.graph_node
    if node is None or node.dataset_id != DATASET_KEY:
        raise ValidationError({"genre": "Genre has no reference graph identity mapping."})
    if not node.is_active:
        return songs.none()
    if coverage == CriteriaCoverage.ONLY:
        parse_subgenres(subgenres, coverage, "global")
        return _select(songs, node=node, include_descendants=False)
    if subgenres in GraphScope:
        return _select(songs, node=node, scope=GraphScope(subgenres))

    tree = "global" if node.state == "global" else "regional"
    legacy_scope = parse_subgenres(subgenres, coverage, tree)
    selected = _select(songs, node=node, scope=_LEGACY_SCOPES[legacy_scope])
    if legacy_scope == SubgenreScope.REGIONAL:
        # The legacy regional selection also includes songs assigned directly to the selected genre.
        selected |= _select(songs, node=node, include_descendants=False)
    return selected
