import operator
from functools import lru_cache, reduce
from uuid import UUID

from django.contrib.postgres.expressions import ArraySubquery
from django.db.models import BigIntegerField, BooleanField, Case, F, Func, OuterRef, Q, QuerySet, Subquery, Value, When
from django.db.models.functions import Coalesce
from rest_framework.exceptions import ValidationError
from the_music_tree_genre_graph import GraphValidationError
from the_music_tree_genre_kit.criteria.selection.coverage import CriteriaCoverage
from the_music_tree_genre_kit.genre_graph.models import (
    GenreGraphAccess,
    GenreGraphAttribution,
    GenreGraphDataset,
    GenreGraphNode,
    GraphScope,
)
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

# Below this many songs, a selection is cheaper as a materialized id array than as a semi-join or a probe:
# the planner otherwise scans the whole song table for a small genre (#728). On staging (31.5 M songs),
# the playable-filtered semi-join times out at 152k and 264k songs where the array answers in 0.2-0.35 s;
# the semi-join only wins again from ~400k (staging measurements, see the README Performance section).
# Above it, `/selection/` pages in pk order probe each song's node (#955), and counts and sorts keep the semi-join.
SMALL_SELECTION_MAX_SONGS = 300_000


class _InIdArray(Func):
    """``<value> = ANY(ARRAY(<subquery>))``: the planner fetches the ids of the subquery first.

    With the song's pk as value, it then probes the song table with them; with a song's node, it tests each song; with
    its genre column, it reads one index range per genre.
    """

    arg_joiner = " = ANY("
    template = "(%(expressions)s))"
    output_field = BooleanField()


def _zero() -> Value:
    return Value(0, output_field=BigIntegerField())


def _selection_size(scope: GraphScope, include_descendants: bool):
    """Songs counted on the canonical genres a selection reaches from the outer genre's node, as a subquery.

    It annotates the genre lookup of ``select_songs``, so sizing a selection costs no query of its own.
    """
    if not include_descendants and scope == GraphScope.EXPRESSIONS:
        return _zero()
    genres = Genre.objects.filter(graph_node__is_active=True)
    if include_descendants:
        genres = genres.filter(
            graph_node__inclusive_ancestors__dataset_id=DATASET_KEY,
            graph_node__inclusive_ancestors__ancestor_id=OuterRef(OuterRef("graph_node_id")),
            graph_node__inclusive_ancestors__scope=scope,
        )
    else:
        genres = genres.filter(graph_node_id=OuterRef(OuterRef("graph_node_id")))
    total = (
        GenreCatalogueCount.objects.filter(genre_id__in=genres.values("pk"))
        .order_by()
        .annotate(total=Func(F("tracks_count"), function="SUM", output_field=BigIntegerField()))
        .values("total")
    )
    return Coalesce(Subquery(total), _zero())


def _selection_parts(coverage: CriteriaCoverage, subgenres, tree: str) -> list[tuple[GraphScope, bool]]:
    """The ``(scope, include_descendants)`` selections whose union a genre filter selects."""
    if coverage == CriteriaCoverage.ONLY:
        parse_subgenres(subgenres, coverage, "global")
        return [(GraphScope.EXTENDED, False)]
    if subgenres in GraphScope:
        return [(GraphScope(subgenres), True)]
    legacy_scope = parse_subgenres(subgenres, coverage, tree)
    parts = [(_LEGACY_SCOPES[legacy_scope], True)]
    if legacy_scope == SubgenreScope.REGIONAL:
        # The legacy regional selection also includes songs assigned directly to the selected genre.
        parts.append((GraphScope.EXTENDED, False))
    return parts


def _parts_size(coverage: CriteriaCoverage, subgenres):
    """Upper bound of the union selected from the outer genre, whichever tree its node is in."""
    by_tree = {}
    for tree in ("global", "regional"):
        try:
            by_tree[tree] = _selection_parts(coverage, subgenres, tree)
        except ValidationError:
            # select_songs raises it again once the genre is read.
            by_tree[tree] = []
    sizes = {
        tree: reduce(operator.add, (_selection_size(*part) for part in parts)) if parts else _zero()
        for tree, parts in by_tree.items()
    }
    if by_tree["global"] == by_tree["regional"]:
        return sizes["global"]
    return Case(
        When(graph_node__state="global", then=sizes["global"]),
        default=sizes["regional"],
        output_field=BigIntegerField(),
    )


def _select(songs: QuerySet, *, node, scope: GraphScope, include_descendants: bool, small: bool) -> QuerySet:
    if not small:
        return select_tracks(songs, node=node, scope=scope, include_descendants=include_descendants)
    attributions = selected_attributions(node=node, scope=scope, include_descendants=include_descendants)
    return songs.filter(_InIdArray(F("pk"), ArraySubquery(attributions.values("track_id"))))


def _selection_track_ids(node: GenreGraphNode, parts: tuple[tuple[GraphScope, bool], ...]) -> QuerySet:
    return (
        reduce(
            operator.or_,
            (
                selected_attributions(node=node, scope=scope, include_descendants=include_descendants)
                for scope, include_descendants in parts
            ),
        )
        .order_by()
        .values("track_id")
    )


def _selected_nodes(node: GenreGraphNode, parts: tuple[tuple[GraphScope, bool], ...]) -> QuerySet:
    """Active nodes whose attributions ``_selection_track_ids`` reads, as a subquery."""
    selected = []
    for scope, include_descendants in parts:
        if include_descendants:
            descendants = GenreGraphAccess.objects.filter(dataset_id=DATASET_KEY, ancestor_id=node.pk, scope=scope)
            selected.append(Q(pk__in=descendants.values("descendant_id")))
        elif scope != GraphScope.EXPRESSIONS:
            selected.append(Q(pk=node.pk))
    nodes = GenreGraphNode.objects.filter(dataset_id=DATASET_KEY, is_active=True)
    if not selected:
        return nodes.none().values("pk")
    return nodes.filter(reduce(operator.or_, selected)).order_by().values("pk")


def _probe(songs: QuerySet, node: GenreGraphNode, parts: tuple[tuple[GraphScope, bool], ...]) -> QuerySet:
    """Walks the songs in pk order and looks up each one's node: a page stops at its limit, whatever the estimate.

    A scalar subquery cannot be rewritten as a semi-join, so the planner has no join to misestimate.
    """
    own_node = (
        GenreGraphAttribution.objects.filter(dataset_id=DATASET_KEY, track_id=OuterRef("pk"))
        .order_by()
        .values("node_id")
    )
    return songs.filter(_InIdArray(Subquery(own_node), ArraySubquery(_selected_nodes(node, parts))))


@lru_cache(maxsize=4096)
def _fits_id_array(
    node: GenreGraphNode, parts: tuple[tuple[GraphScope, bool], ...], _revision: UUID, _membership_revision: UUID
) -> bool:
    # This is a plan choice, not a count supplied to clients. A bounded index read avoids counting the largest scopes.
    return _selection_track_ids(node, parts)[: SMALL_SELECTION_MAX_SONGS + 1].count() <= SMALL_SELECTION_MAX_SONGS


def require_reference_graph() -> GenreGraphDataset:
    try:
        return reference_dataset()
    except GraphValidationError as error:
        raise ValidationError({"graph": str(error)}) from error


def attributed_songs(songs: QuerySet) -> QuerySet:
    require_reference_graph()
    return songs.filter(pk__in=effective_attributions(key=DATASET_KEY).values("track_id"))


def _resolved_genre(genres: QuerySet, *, genre_id, coverage: CriteriaCoverage, subgenres):
    """The canonical genre, its node and selection parts; None when the genre selects nothing."""
    try:
        genre = genres.get(pk=genre_id)
    except Genre.DoesNotExist:
        return None
    node = genre.graph_node
    if node is None or node.dataset_id != DATASET_KEY:
        raise ValidationError({"genre": "Genre has no reference graph identity mapping."})
    if not node.is_active:
        return None
    tree = "global" if node.state == "global" else "regional"
    return genre, node, _selection_parts(coverage, subgenres, tree)


def selected_node_ids(*, genre_id, coverage: CriteriaCoverage, subgenres=None) -> set[int]:
    """Active nodes whose attributions the genre selection counts, read in one graph-access query.

    The projection sums its exact buckets over these nodes. Inactive nodes fold into genreless there, so
    they may appear here without changing the sum. The caller validates the reference graph (one read per request).
    """
    resolved = _resolved_genre(
        Genre.objects.select_related("graph_node"), genre_id=genre_id, coverage=coverage, subgenres=subgenres
    )
    if resolved is None:
        return set()
    _, node, parts = resolved
    nodes = {node.pk} if any(not inc and scope != GraphScope.EXPRESSIONS for scope, inc in parts) else set()
    scopes = [scope for scope, inc in parts if inc]
    if scopes:
        descendants = GenreGraphAccess.objects.filter(
            reduce(operator.or_, (Q(scope=scope) for scope in scopes)),
            dataset_id=node.dataset_id,
            ancestor_id=node.pk,
        )
        nodes.update(descendants.values_list("descendant_id", flat=True))
    return nodes


def select_songs_by_membership_genre(
    songs: QuerySet, *, genre_id, coverage: CriteriaCoverage, subgenres=None
) -> QuerySet:
    """The same songs as ``select_songs``, matched on the genre column the database derives from the attributions.

    For counting playable songs (#956): together with the playable predicate, the count reads only
    ``grow_song_playable_genre_idx``, whatever the genre's size and its share of playable songs.
    """
    require_reference_graph()
    resolved = _resolved_genre(
        Genre.objects.select_related("graph_node"), genre_id=genre_id, coverage=coverage, subgenres=subgenres
    )
    if resolved is None:
        return songs.none()
    _, node, parts = resolved
    genres = Genre.objects.filter(graph_node_id__in=_selected_nodes(node, tuple(parts))).order_by().values("pk")
    return songs.filter(_InIdArray(F("membership_genre_id"), ArraySubquery(genres)))


def selected_genre_attributions(*, genre_id, coverage: CriteriaCoverage, subgenres=None) -> QuerySet:
    """One attribution per song of ``select_songs``, matched on the node.

    For counting whole selections (#993): with a ``track_id`` range, the count reads only
    ``graph_attribution_node_cover``.
    """
    require_reference_graph()
    resolved = _resolved_genre(
        Genre.objects.select_related("graph_node"), genre_id=genre_id, coverage=coverage, subgenres=subgenres
    )
    if resolved is None:
        return GenreGraphAttribution.objects.none()
    _, node, parts = resolved
    return GenreGraphAttribution.objects.filter(
        _InIdArray(F("node_id"), ArraySubquery(_selected_nodes(node, tuple(parts)))), dataset_id=DATASET_KEY
    )


def select_songs(
    songs: QuerySet,
    *,
    genre_id,
    coverage: CriteriaCoverage,
    subgenres=None,
    use_legacy_size: bool = True,
    pk_page: bool = False,
) -> QuerySet:
    """``pk_page``: the caller reads a bounded number of rows in pk order (only without ``use_legacy_size``).

    A count must leave it unset: past the threshold it would walk every song of the catalogue.
    """
    dataset = require_reference_graph()
    genres = Genre.objects.select_related("graph_node")
    if use_legacy_size:
        genres = genres.annotate(selection_size=_parts_size(coverage, subgenres))
    resolved = _resolved_genre(genres, genre_id=genre_id, coverage=coverage, subgenres=subgenres)
    if resolved is None:
        return songs.none()
    genre, node, parts = resolved
    if not use_legacy_size:
        selection = tuple(parts)
        track_ids = _selection_track_ids(node, selection)
        if _fits_id_array(node, selection, dataset.revision, dataset.membership_revision):
            return songs.filter(_InIdArray(F("pk"), ArraySubquery(track_ids)))
        if pk_page:
            return _probe(songs, node, selection)
        return songs.filter(pk__in=track_ids)
    small = genre.selection_size <= SMALL_SELECTION_MAX_SONGS
    selections = [_select(songs, node=node, scope=scope, include_descendants=inc, small=small) for scope, inc in parts]
    selected = selections[0]
    for other in selections[1:]:
        selected |= other
    return selected
