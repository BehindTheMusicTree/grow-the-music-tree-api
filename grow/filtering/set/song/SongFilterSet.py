from django.db.models import BooleanField, Case, ExpressionWrapper, F, IntegerField, QuerySet, When
from django.db.models.functions import Cast, Coalesce
from django_filters import BooleanFilter, CharFilter, ChoiceFilter, UUIDFilter
from rest_framework.exceptions import NotFound, ParseError, ValidationError
from the_music_tree_api_kit.filtering.filter.char.EmptiableCharFilter import EmptiableCharFilter
from the_music_tree_api_kit.filtering.filter.char.RelatedObjectCharFilter import RelatedObjectCharFilter
from the_music_tree_api_kit.filtering.set.private_unique_resource.PrivateUniqueResourceFilterSet import (
    PrivateUniqueResourceFilterSet,
)
from the_music_tree_genre_kit.criteria.selection.coverage import parse_coverage

from grow.filtering.filter.ArtistNameFilter import ArtistNameFilter
from grow.genre_graph.selection import select_songs, select_songs_by_membership_genre
from grow.genre_graph.song_selection import parse_genre, select_genre_songs
from grow.model.album.Fields import Fields as AlbumFields
from grow.model.artist.Fields import Fields as ArtistFields
from grow.model.song.Fields import Fields as ModelFields
from grow.model.song.Song import Song
from grow.view.pagination.keyset import PLAYABLE_KEY, SORT_KEY, seek
from grow.view.pagination.OptionalTotalPagination import (
    CURSOR_PARAM,
    NO_TOTAL_PARAM,
    PAGINATION_PARAM,
    PLAYABLE_FIRST_PARAM,
    wants_cursor,
    wants_playable_first,
    wants_total,
)
from grow.view.pagination.song_cursor import cursor_ordering
from grow.youtube_regions import attemptable, viewer_country, with_region_status

from .Fields import Fields

ALBUM_YEAR = f"{ModelFields.ALBUM}__{AlbumFields.YEAR}"
ORDERINGS = {
    "title": F(ModelFields.TITLE),
    # The song's MusicBrainz first-release year, else its album's (a free-text column, so only four-digit years cast).
    "albumYear": Coalesce(
        F(ModelFields.FIRST_RELEASE_YEAR),
        Case(When(**{f"{ALBUM_YEAR}__regex": r"^[0-9]{4}$"}, then=Cast(ALBUM_YEAR, IntegerField()))),
    ),
}
DEFAULT_ORDERING = F(ModelFields.CREATED_ON)  # the viewset's default, see AppModelViewSet.queryset


class SongFilterSet(PrivateUniqueResourceFilterSet):
    allowed_non_filter_params = PrivateUniqueResourceFilterSet.allowed_non_filter_params | {
        NO_TOTAL_PARAM,
        CURSOR_PARAM,
        PAGINATION_PARAM,
    }

    title = CharFilter(field_name=ModelFields.TITLE, lookup_expr="icontains")
    artists_name = ArtistNameFilter(field_name=ModelFields.ARTISTS, field_name_public=Fields.ARTISTS_NAME)
    album_name = RelatedObjectCharFilter(
        primary_field=AlbumFields.NAME_INTERNAL,
        field_name=ModelFields.ALBUM,
        field_name_public=Fields.ALBUM_NAME,
        lookup_expr="icontains",
    )
    genre_name = CharFilter(method="filter_genre_name")
    genre = UUIDFilter(method="filter_genre")
    coverage = CharFilter(method="filter_coverage")
    subgenres = CharFilter(method="filter_coverage")
    genre_is_umbrella = BooleanFilter(method="filter_genre_is_umbrella")
    artist = UUIDFilter(field_name=ModelFields.ARTISTS)
    playable = BooleanFilter(method="filter_playable")
    # Applied in filter_queryset and by the cursor pagination, which read it with `wants_playable_first`.
    playable_first = BooleanFilter(method="filter_playable_first")
    ordering = ChoiceFilter(
        choices=[(f"{sign}{key}", f"{sign}{key}") for key in ORDERINGS for sign in ("", "-")], method="filter_ordering"
    )
    language = EmptiableCharFilter(
        field_name_public=ModelFields.LANGUAGE, field_name=ModelFields.LANGUAGE, lookup_expr="icontains"
    )

    class Meta:
        model = Song
        fields = [Fields.TITLE, Fields.LANGUAGE, *PrivateUniqueResourceFilterSet.get_date_fields()]

    def filter_genre_name(self, queryset: QuerySet[Song], name: str, value: str) -> QuerySet[Song]:
        from the_music_tree_genre_kit.genre_graph.storage import effective_attributions

        from grow.genre_graph.selection import require_reference_graph
        from grow.genre_graph.service import DATASET_KEY
        from grow.model.criteria.children.genre.Genre import Genre

        require_reference_graph()
        nodes = Genre.objects.filter(_name__icontains=value).values("graph_node_id")
        attributions = effective_attributions(key=DATASET_KEY).filter(node_id__in=nodes)
        return queryset.filter(pk__in=attributions.values("track_id"))

    def filter_genre_is_umbrella(self, queryset: QuerySet[Song], name: str, value: bool) -> QuerySet[Song]:
        from the_music_tree_genre_kit.genre_graph.storage import tracks_needing_refinement

        from grow.genre_graph.selection import require_reference_graph
        from grow.genre_graph.service import DATASET_KEY

        require_reference_graph()
        refining = tracks_needing_refinement(queryset, key=DATASET_KEY)
        return refining if value else queryset.exclude(pk__in=refining.values("pk"))

    def filter_genre(self, queryset: QuerySet[Song], name: str, value) -> QuerySet[Song]:
        """Select normalized semantic attributions, independently of display parents."""
        coverage = parse_coverage(self.data.get("coverage"))
        return select_songs(
            queryset,
            genre_id=value,
            coverage=coverage,
            subgenres=self.data.get("subgenres"),
        )

    def filter_coverage(self, queryset: QuerySet[Song], name: str, value: str) -> QuerySet[Song]:
        return queryset

    def filter_playable(self, queryset: QuerySet[Song], name: str, value: bool) -> QuerySet[Song]:
        country = viewer_country(self.request)
        queryset = with_region_status(queryset, country)
        predicate = attemptable(country)
        return queryset.filter(predicate if value else ~predicate)

    def filter_playable_first(self, queryset: QuerySet[Song], name: str, value: bool) -> QuerySet[Song]:
        return queryset

    def _playable_first(self, queryset: QuerySet[Song], cursor_mode: bool) -> QuerySet[Song]:
        """Marks each row's part (playable or not, as `playable=true` means it). Numbered pages sort on it; cursor
        pages walk the parts in turn (OptionalTotalPagination)."""
        if Fields.FROM in self.data:
            raise ParseError(f"`{Fields.FROM}` is not supported with `{PLAYABLE_FIRST_PARAM}`.")
        country = viewer_country(self.request)
        queryset = with_region_status(queryset, country).annotate(
            **{PLAYABLE_KEY: ExpressionWrapper(attemptable(country), output_field=BooleanField())}
        )
        if cursor_mode:
            return queryset
        # Each part keeps the order the plain list has in the same paging mode.
        return queryset.order_by(F(PLAYABLE_KEY).desc(), *(queryset.query.order_by or ("pk",)))

    def filter_from(self, queryset: QuerySet[Song], name: str, value) -> QuerySet[Song]:
        # Applied in filter_queryset, once the other filters and the ordering it pages through are known.
        return queryset

    def filter_ordering(self, queryset: QuerySet[Song], name: str, value: str) -> QuerySet[Song]:
        field = ORDERINGS[value.lstrip("-")]
        descending = value.startswith("-")
        # Album-less songs last either way; pk tie-breaker so OFFSET pages over tied rows neither repeat nor skip.
        return queryset.order_by(
            field.desc(nulls_last=True) if descending else field.asc(nulls_last=True),
            "-pk" if descending else "pk",
        )

    def _cursor_mode(self) -> bool:
        # The filterset is also built without a request (tests/integration/criteria/test_reference_graph.py).
        return self.request is not None and wants_cursor(self.request)

    def _pk_by_default(self) -> bool:
        """Without `ordering`, cursor and no-total pages sort by pk: Postgres need not sort a genre's whole subtree.
        The one place deciding the default for both ORDER BY and `from`."""
        return self.request is not None and (wants_cursor(self.request) or wants_total(self.request) is False)

    def filter_queryset(self, queryset: QuerySet[Song]) -> QuerySet[Song]:
        parse_coverage(self.data.get("coverage"), criteria_selected=bool(self.data.get("genre")))
        if self.data.get("subgenres") is not None and not self.data.get("genre"):
            raise ValidationError({"subgenres": "Subgenre scope requires a genre selection."})
        queryset = super().filter_queryset(queryset)
        ordering = self.form.cleaned_data.get("ordering")
        cursor_mode = self._cursor_mode()
        if not ordering and cursor_mode and (ordering := cursor_ordering(self.data)):
            queryset = self.filter_ordering(queryset, "ordering", ordering)
        by_pk = not ordering and self._pk_by_default()
        if by_pk:
            queryset = queryset.order_by("pk")
        if self.request is not None and wants_playable_first(self.request):
            queryset = self._playable_first(queryset, cursor_mode)
        anchor_uuid = self.form.cleaned_data.get(Fields.FROM)
        if anchor_uuid is not None and cursor_mode and CURSOR_PARAM in self.data:
            raise ParseError(f"`{Fields.FROM}` and `{CURSOR_PARAM}` are mutually exclusive.")
        # Cursor pages read the last row's key to build the next cursor.
        if anchor_uuid is None and not (cursor_mode and ordering):
            return queryset
        key = ORDERINGS[ordering.lstrip("-")] if ordering else (F("pk") if by_pk else DEFAULT_ORDERING)
        queryset = queryset.annotate(**{SORT_KEY: key})
        if anchor_uuid is None:
            return queryset
        return self._at_or_after(queryset, anchor_uuid, bool(ordering and ordering[0] == "-"), keyed=not by_pk)

    @staticmethod
    def _at_or_after(queryset: QuerySet[Song], anchor_uuid, descending: bool, *, keyed: bool) -> QuerySet[Song]:
        """`from`: the rows at or after the anchor in the active ordering (sort key nulls last, then pk), anchor
        included; 404 if the anchor isn't among the filtered rows."""
        # One query: an exists() check then a fetch could 500 if the anchor vanished in between.
        values = list(queryset.filter(pk=anchor_uuid).values_list(SORT_KEY, flat=True)[:1])
        if not values:
            raise NotFound(f"Song {anchor_uuid} is not in this list.")
        return seek(queryset, values[0], anchor_uuid, descending=descending, inclusive=True, keyed=keyed)


# `from` is a Python keyword, so it can't be declared as a class attribute.
SongFilterSet.base_filters[Fields.FROM] = UUIDFilter(method="filter_from")


class SelectionSongFilterSet(SongFilterSet):
    genre = CharFilter(method="filter_genre", required=True)
    # Ordering a whole genre exceeds the statement timeout on large ones; an artist bounds the rows to sort.
    ordering = ChoiceFilter(choices=[("title", "title")], method="filter_ordering")

    def __init__(self, *args, counting: bool = False, playable_part: bool = False, **kwargs):
        """``playable_part``: the queryset serves the playable part of a `playable_first` page."""
        super().__init__(*args, **kwargs)
        self._counting = counting
        self._playable_part = playable_part

    def filter_queryset(self, queryset: QuerySet[Song]) -> QuerySet[Song]:
        # A blank `artist` filters nothing but still implies the artist list's title ordering.
        if cursor_ordering(self.data) and self.form.cleaned_data.get("artist") is None:
            raise ValidationError({"ordering": "Ordering requires an artist."})
        return super().filter_queryset(queryset)

    def filter_genre(self, queryset: QuerySet[Song], name: str, value: str) -> QuerySet[Song]:
        genre = parse_genre(value)
        playable_count = self._counting and self.form.cleaned_data.get("playable") is True
        if playable_count and genre is not None and not self.data.get("artist"):
            return select_songs_by_membership_genre(
                queryset,
                genre_id=genre,
                coverage=parse_coverage(self.data.get("coverage")),
                subgenres=self.data.get("subgenres"),
            )
        return select_genre_songs(
            queryset,
            genre=genre,
            coverage=self.data.get("coverage"),
            subgenres=self.data.get("subgenres"),
            # `/selection/` always pages by cursor: without an ordering (nor an artist, which implies one), by pk.
            pk_page=not self._counting and not cursor_ordering(self.data),
            playable_only=self._playable_part or self.form.cleaned_data.get("playable") is True,
            country=viewer_country(self.request),
        )


SelectionSongFilterSet.base_filters[Fields.FROM] = UUIDFilter(method="filter_from")
