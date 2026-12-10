from typing import Any

from rest_framework.request import Request
from the_music_tree_genre_kit.filtering.set.manual_playlist.ManualPlaylistFilterSet import ManualPlaylistFilterSet
from the_music_tree_genre_kit.view.viewset.playlist.PlaylistTracksActionMixin import PLAY_ORDERING

from grow.genre_graph.snapshot import graph_snapshot
from grow.model.playlist.children.manual.ManualPlaylist import ManualPlaylist
from grow.serializer.model.playlist.children.manual.input.post import ManualPlaylistPostSerializer
from grow.serializer.model.playlist.children.manual.input.put import ManualPlaylistPutSerializer
from grow.serializer.model.playlist.children.manual.output.detailed import ManualPlaylistDetailedSerializer
from grow.serializer.model.playlist.children.manual.output.simple import ManualPlaylistSimpleSerializer
from grow.serializer.model.track_playlist_rel.output.in_page import TrackPlaylistRelInPageSerializer
from grow.view.viewset.GrowModelViewSet import GrowModelViewSet
from grow.view.viewset.model.playlist.RegionPlaylistTracksMixin import TRACKS_SCHEMA, RegionPlaylistTracksMixin


@TRACKS_SCHEMA
class ManualPlaylistViewSet(RegionPlaylistTracksMixin, GrowModelViewSet[ManualPlaylist]):
    track_playlist_rel_serializer_class = TrackPlaylistRelInPageSerializer

    def __init__(self, **kwargs):
        super().__init__(
            model_class=ManualPlaylist,
            filterset_class=ManualPlaylistFilterSet,
            simple_serializer_class=ManualPlaylistSimpleSerializer,
            detailed_serializer_class=ManualPlaylistDetailedSerializer,
            create_serializer_class=ManualPlaylistPostSerializer,
            update_serializer_class=ManualPlaylistPutSerializer,
            **kwargs,
        )

    def get_track_playlist_rel_ordering(self, playlist):
        # Manual playlists are always in play order: skip the genre check, which would query the criteria link.
        return PLAY_ORDERING

    def _get_manager_write_kwargs(self, request: Request) -> dict[str, Any]:
        # Manual playlists are not history-tracked: their manager and model take no `actor`.
        return {}

    def create(self, request, *args, **kwargs):
        return self._handle_post(request)

    @graph_snapshot
    def list(self, *args, **kwargs):
        return self._handle_list()

    @graph_snapshot
    def retrieve(self, *args, **kwargs):
        return self._handle_retrieve()

    def update(self, request, *args, **kwargs):
        return self._handle_update(request)
