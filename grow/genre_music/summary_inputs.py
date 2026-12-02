from django.db.models import Case, CharField, IntegerField, OuterRef, Q, Subquery, UUIDField, Value, When
from django.db.models.functions import Cast, Coalesce
from the_music_tree_genre_kit.genre_graph.models import GenreGraphAccess

from grow.genre_graph.closure import select_closures, selected_closure_cache
from grow.genre_graph.models import GenreClassificationParent
from grow.genre_graph.service import DATASET_KEY
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from grow.model.playlist.GenreCatalogueCount import GenreCatalogueCount
from grow.model.playlist.GenreMembershipCount import GenreMembershipCount

_catalogue_rows: tuple[object, tuple] | None = None


def clear_summary_inputs_cache() -> None:
    global _catalogue_rows
    _catalogue_rows = None


def catalogue_count_annotation():
    """Projected catalogue count per genre playlist, read inside the caller's statement.

    Sparse projection: a missing bucket means zero; the Genreless playlist (no criteria) reads the NULL bucket.
    """
    bucket = GenreCatalogueCount.objects.order_by()
    return Coalesce(
        Case(
            When(criteria_id__isnull=True, then=Subquery(bucket.filter(genre_id__isnull=True).values("tracks_count"))),
            default=Subquery(bucket.filter(genre_id=OuterRef("criteria_id")).values("tracks_count")),
            output_field=IntegerField(),
        ),
        Value(0),
        output_field=IntegerField(),
    )


def summary_inputs(playlist_ids):
    """Read version, catalogue/graph and selected memberships in one statement snapshot.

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
    graph = GenrePlaylist.objects.filter(user__isnull=True).annotate(
        input_kind=Value(0),
        input_version=version,
        catalogue_count=Value(0, output_field=IntegerField()),
        track_genre=null_uuid,
    )
    if cached is not None:
        graph = graph.exclude(input_version=cached[0])
    graph_rows = graph.order_by().values_list(
        "input_kind",
        "input_version",
        "pk",
        "criteria_id",
        "catalogue_count",
        "criteria__tree_name",
        "track_genre",
    )
    token_row = (
        GenreTreeVersion.objects.filter(pk=1)
        .annotate(
            input_kind=Value(1),
            playlist=null_uuid,
            genre=null_uuid,
            count=Value(0, output_field=IntegerField()),
            tree=Value("", output_field=CharField()),
        )
        .order_by()
        .values_list("input_kind", "token", "playlist", "genre", "count", "tree", "closure_token")
    )
    membership_rows = (
        GenreMembershipCount.objects.filter(playlist_id__in=playlist_ids)
        .annotate(
            input_kind=Value(2),
            input_version=version,
            tree=Value("", output_field=CharField()),
        )
        .order_by()
        .values_list(
            "input_kind",
            "input_version",
            "playlist_id",
            "playlist__criteria_playlist__criteria_id",
            "tracks_count",
            "tree",
            "genre_id",
        )
    )
    catalogue_rows = (
        GenreCatalogueCount.objects.annotate(
            input_kind=Value(3),
            input_version=version,
            playlist=null_uuid,
            tree=Value("", output_field=CharField()),
            track_genre=null_uuid,
        )
        .order_by()
        .values_list("input_kind", "input_version", "playlist", "genre_id", "tracks_count", "tree", "track_genre")
    )
    # The closures of the selected genres not cached under the current closure token, so no request reads the
    # whole graph or its payload and a song write rereads none. A descendant without a canonical genre drops out
    # of the inner join.
    selected_access = GenreGraphAccess.objects.filter(
        dataset_id=DATASET_KEY,
        ancestor__is_active=True,
        descendant__is_active=True,
        ancestor__grow_criteria__criteria_playlist__uuid__in=playlist_ids,
    )
    if cached_closures is not None:
        missing = [playlist for playlist in playlist_ids if playlist not in cached_closures[1]]
        selected_access = selected_access.annotate(closure_version=closure_version).filter(
            Q(ancestor__grow_criteria__criteria_playlist__uuid__in=missing) | ~Q(closure_version=cached_closures[0])
        )
    closure_rows_query = (
        selected_access.annotate(
            input_kind=Value(4), input_version=version, count=Value(0, output_field=IntegerField())
        )
        .order_by()
        .values_list(
            "input_kind",
            "input_version",
            "ancestor__grow_criteria__criteria_playlist__uuid",
            "ancestor__grow_criteria__pk",
            "count",
            "scope",
            "descendant__grow_criteria__pk",
        )
    )
    parent_rows_query = (
        GenreClassificationParent.objects.filter(child__criteria_playlist__uuid__in=playlist_ids)
        .annotate(
            input_kind=Value(5),
            input_version=version,
            playlist=null_uuid,
            count=Value(0, output_field=IntegerField()),
            parent_name=Cast("parent___name", CharField()),
        )
        .order_by()
        .values_list("input_kind", "input_version", "playlist", "child_id", "count", "parent_name", "parent_id")
    )
    # Read sparse buckets once, instead of a correlated lookup for every graph row.
    catalogue, memberships, counts, token, closure_token = [], [], {}, None, None
    closures, parents = [], []
    for kind, row_token, playlist, genre, count, tree, track_genre in graph_rows.union(
        token_row, membership_rows, catalogue_rows, closure_rows_query, parent_rows_query, all=True
    ):
        if kind == 0:
            catalogue.append((playlist, genre, count, tree))
        elif kind == 1:
            token, closure_token = row_token, track_genre
        elif kind == 3:
            counts[genre] = count
        elif kind == 4:
            closures.append((playlist, genre, tree, track_genre))
        elif kind == 5:
            parents.append((genre, tree, track_genre))
        else:
            memberships.append((playlist, genre, track_genre, count))
    if token is None:
        raise GenreTreeVersion.DoesNotExist("Genre tree version singleton is missing")
    if cached is not None and cached[0] == token:
        rows = cached[1]
    else:
        rows = tuple((playlist, genre, counts.get(genre, 0), tree) for playlist, genre, _, tree in catalogue)
        _catalogue_rows = token, rows
    selected = select_closures(closure_token, playlist_ids, rows, closures)
    return rows, memberships, selected, tuple(sorted(parents, key=str)), token
