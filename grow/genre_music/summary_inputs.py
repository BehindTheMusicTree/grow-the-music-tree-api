from django.db.models import Case, CharField, IntegerField, Q, Subquery, UUIDField, Value, When
from django.db.models.functions import Cast

from grow.genre_graph.closure import select_closures, selected_closure_cache
from grow.genre_graph.models import (
    CLASSIFICATION_SCOPE,
    ClassificationEdgeType,
    GenreClassificationParent,
    GenreClosure,
)
from grow.genre_graph.parents import build_links, parent_rows, root_rows
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.genre_catalogue.GenreCatalogueCount import GenreCatalogueCount
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion

_catalogue_rows: tuple[object, tuple] | None = None


def clear_summary_inputs_cache() -> None:
    global _catalogue_rows
    _catalogue_rows = None


def summary_inputs(genre_ids):
    """Read version, catalogue counts, graph and selected closures in one statement snapshot.

    A token identifies committed source contents, including catalogue counters.
    Cached inputs can replace graph rows only when this statement sees that same
    token. A writer's uncommitted random token disappears on rollback, so it
    cannot expose those cached contents to another transaction.
    """
    global _catalogue_rows
    cached = _catalogue_rows
    cached_closures = selected_closure_cache()
    version = Subquery(GenreTreeVersion.objects.filter(pk=1).values("token"))
    closure_version = Subquery(GenreTreeVersion.objects.filter(pk=1).values("closure_token"))
    # Typed: as the first UNION branch, an untyped NULL would make Postgres type the column as text.
    null_uuid = Cast(Value(None), UUIDField())
    graph = Genre.objects.all().annotate(
        input_kind=Value(0),
        input_version=version,
        count=Value(0, output_field=IntegerField()),
        ref=null_uuid,
    )
    if cached is not None:
        graph = graph.exclude(input_version=cached[0])
    graph_rows = graph.order_by().values_list("input_kind", "input_version", "pk", "count", "tree_name", "ref")
    token_row = (
        GenreTreeVersion.objects.filter(pk=1)
        .annotate(
            input_kind=Value(1),
            key=null_uuid,
            count=Value(0, output_field=IntegerField()),
            label=Value("", output_field=CharField()),
        )
        .order_by()
        .values_list("input_kind", "token", "key", "count", "label", "closure_token")
    )
    catalogue_rows = (
        GenreCatalogueCount.objects.annotate(
            input_kind=Value(3),
            input_version=version,
            label=Value("", output_field=CharField()),
            ref=null_uuid,
        )
        .order_by()
        .values_list("input_kind", "input_version", "genre_id", "tracks_count", "label", "ref")
    )
    # The closures of the selected genres not cached under the current closure token, from the publication-time
    # projection, so no request joins the graph tables or reads its payload and a song write rereads none.
    # The classification closures are read for roots only, below.
    selected_closures = GenreClosure.objects.filter(ancestor_id__in=genre_ids).exclude(scope=CLASSIFICATION_SCOPE)
    if cached_closures is not None:
        missing = [genre for genre in genre_ids if genre not in cached_closures[1]]
        selected_closures = selected_closures.annotate(closure_version=closure_version).filter(
            Q(ancestor_id__in=missing) | ~Q(closure_version=cached_closures[0])
        )
    closure_rows_query = (
        # The token is constant: NULLs keep large closures cheap to transfer.
        selected_closures.annotate(
            input_kind=Value(4), input_version=null_uuid, count=Value(0, output_field=IntegerField())
        )
        .order_by()
        .values_list("input_kind", "input_version", "ancestor_id", "count", "scope", "descendant_id")
    )
    parent_rows_query = (
        parent_rows(GenreClassificationParent.objects.filter(child_id__in=genre_ids))
        .annotate(
            input_kind=Case(
                When(type=ClassificationEdgeType.SUCCESSION, then=Value(6)),
                default=Value(5),
                output_field=IntegerField(),
            ),
            input_version=version,
            count=Value(0, output_field=IntegerField()),
        )
        .order_by()
        .values_list("input_kind", "input_version", "child_id", "count", "parent_name", "parent_id")
    )
    root_rows_query = (
        root_rows(genre_ids)
        .annotate(input_kind=Value(7), input_version=version, count=Value(0, output_field=IntegerField()))
        .order_by()
        .values_list("input_kind", "input_version", "descendant_id", "count", "root_name", "ancestor_id")
    )
    # Read sparse buckets once, instead of a correlated lookup for every graph row.
    catalogue, counts, token, closure_token = [], {}, None, None
    closures, parents, roots = [], [], []
    for kind, row_token, key, count, label, ref in graph_rows.union(
        token_row, catalogue_rows, closure_rows_query, parent_rows_query, root_rows_query, all=True
    ):
        if kind == 0:
            catalogue.append((key, label))
        elif kind == 1:
            token, closure_token = row_token, ref
        elif kind == 3:
            counts[key] = count
        elif kind == 4:
            closures.append((key, label, ref))
        elif kind in (5, 6):
            edge_type = ClassificationEdgeType.SUCCESSION if kind == 6 else ClassificationEdgeType.CLASSIFICATION
            parents.append((key, label, ref, edge_type.value))
        else:
            roots.append((key, label, ref))
    if token is None:
        raise GenreTreeVersion.DoesNotExist("Genre tree version singleton is missing")
    if cached is not None and cached[0] == token:
        rows = cached[1]
    else:
        rows = tuple((genre, counts.get(genre, 0), tree) for genre, tree in catalogue)
        _catalogue_rows = token, rows
    selected = select_closures(closure_token, genre_ids, rows, closures)
    return rows, selected, build_links(parents, roots), token
