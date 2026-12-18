import uuid

from django.db.models import F, Q
from django.db.models.expressions import OrderBy
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.serializers import Serializer
from the_music_tree_api_kit.view.viewset.model.AppModelViewSet import AppModelViewSet

from the_music_tree_genre_kit.criteria.track_playlist_rel.Fields import Fields
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel

FROM_QUERY_PARAM = "from"
AFTER_QUERY_PARAM = "after"

# Play order: position ascending, unpositioned last, then pk.
PLAY_ORDERING: tuple[str, ...] = (Fields.POSITION, "pk")
# Membership order for playlists without a play order: track id, unique per playlist.
TRACK_ID_ORDERING: tuple[str, ...] = ("track_id",)


class PlaylistTracksActionMixin:
    """
    Adds a paginated `{uuid}/tracks` action listing the playlist's track relations in the
    order given by `get_track_playlist_rel_ordering` (play order by default). Mix into an
    `AppModelViewSet` subclass for a playlist viewset and set `track_playlist_rel_serializer_class`.

    `?from=<track uuid>` starts the list at that track's relation (inclusive); `?after=<track uuid>`
    starts just past it (exclusive, for keyset-style walks). Both are 404 if the track is not in the
    playlist and 400 if the value is not a UUID; they cannot be combined.
    """

    track_playlist_rel_serializer_class: type[Serializer]

    def get_track_playlist_rel_queryset(self, playlist):
        """Consumers can restrict tracks before counting, anchoring and pagination."""
        return TrackPlaylistRel.objects.filter(**{Fields.PLAYLIST: playlist.pk})

    def get_track_playlist_rel_ordering(self, playlist) -> tuple[str, ...]:
        """Consumers return TRACK_ID_ORDERING for playlists without a play order."""
        return PLAY_ORDERING

    @action(detail=True, methods=["get"], url_path="tracks")
    def tracks(self, request, *args, **kwargs):
        playlist = self.get_object()  # type: ignore[attr-defined]
        queryset = self.get_track_playlist_rel_queryset(playlist)
        ordering = self.get_track_playlist_rel_ordering(playlist)
        from_track = request.query_params.get(FROM_QUERY_PARAM)
        after_track = request.query_params.get(AFTER_QUERY_PARAM)
        if from_track is not None and after_track is not None:
            raise ValidationError({AFTER_QUERY_PARAM: f"Cannot be combined with {FROM_QUERY_PARAM}."})
        if from_track is not None:
            anchor = _anchor_rel(queryset, from_track, FROM_QUERY_PARAM)
            queryset = queryset.filter(_at_or_after(anchor, ordering))
        if after_track is not None:
            anchor = _anchor_rel(queryset, after_track, AFTER_QUERY_PARAM)
            queryset = queryset.filter(_after(anchor, ordering))
        queryset = queryset.order_by(*_order_by(ordering))
        serializer_class = self.track_playlist_rel_serializer_class
        page = self.paginate_queryset(AppModelViewSet._eager_load(serializer_class, queryset))  # type: ignore[attr-defined]
        return self.get_paginated_response(
            serializer_class(page, many=True, context=self.get_serializer_context()).data
        )  # type: ignore[attr-defined]


def _anchor_rel(queryset, track_uuid: str, param: str) -> TrackPlaylistRel:
    try:
        uuid.UUID(track_uuid)
    except ValueError:
        raise ValidationError({param: "Must be a track UUID."}) from None
    anchor = queryset.filter(**{f"{Fields.TRACK_INTERNAL}__uuid": track_uuid}).first()
    if anchor is None:
        raise NotFound(f"Track {track_uuid} is not in this playlist.")
    return anchor


def _order_by(ordering: tuple[str, ...]) -> list[str | OrderBy]:
    if ordering == PLAY_ORDERING:
        return [F(Fields.POSITION).asc(nulls_last=True), "pk"]
    if ordering == TRACK_ID_ORDERING:
        return ["track_id"]
    raise ValueError(f"Unsupported track playlist rel ordering: {ordering}")


def _at_or_after(anchor: TrackPlaylistRel, ordering: tuple[str, ...]) -> Q:
    return _from_anchor(anchor, ordering, inclusive=True)


def _after(anchor: TrackPlaylistRel, ordering: tuple[str, ...]) -> Q:
    return _from_anchor(anchor, ordering, inclusive=False)


def _from_anchor(anchor: TrackPlaylistRel, ordering: tuple[str, ...], *, inclusive: bool) -> Q:
    if ordering == TRACK_ID_ORDERING:
        return Q(track_id__gte=anchor.track_id) if inclusive else Q(track_id__gt=anchor.track_id)
    if ordering != PLAY_ORDERING:
        raise ValueError(f"Unsupported track playlist rel ordering: {ordering}")
    pk_lookup = "pk__gte" if inclusive else "pk__gt"
    unpositioned_from_anchor = Q(**{f"{Fields.POSITION}__isnull": True, pk_lookup: anchor.pk})
    if anchor.position is None:
        return unpositioned_from_anchor
    return (
        Q(**{f"{Fields.POSITION}__gt": anchor.position})
        | Q(**{Fields.POSITION: anchor.position, pk_lookup: anchor.pk})
        | Q(**{f"{Fields.POSITION}__isnull": True})
    )
