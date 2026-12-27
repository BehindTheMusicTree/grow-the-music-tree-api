from django.conf import settings
from django.urls import include, path
from rest_framework import routers

from grow.openapi.views import CachedSchemaView
from grow.view.auth_me import AuthMeView
from grow.view.curation import (
    CurationEdgesView,
    CurationEdgeView,
    CurationEntriesView,
    CurationEntryView,
    CurationExportView,
    CurationGenresView,
    CurationGenreView,
    CurationHistoryView,
    CurationItemsView,
    CurationListsView,
    CurationReviewView,
    CurationRulesView,
    CurationStatusView,
    CurationWikidataItemsView,
    CurationWikidataResolutionsView,
    GenreAliasTargetsView,
    PlaceAnchorResolutionView,
)
from grow.view.genealogy import GenealogyImportView, GenealogyView
from grow.view.genre_graph import (
    ReferenceGraphImportRunsView,
    ReferenceGraphRestoreView,
    ReferenceGraphRevisionView,
    ReferenceGraphRootsView,
    ReferenceGraphView,
    SongAttributionsRestoreView,
    SongAttributionsView,
)
from grow.view.health import HealthCheckView
from grow.view.import_run import ImportRunLatestView, ImportRunListView, ImportRunUnresolvedGenreTagsView
from grow.view.pipeline_run import (
    PipelineArtistsRecoveryView,
    PipelineGoldFingerprintsView,
    PipelineRunCancelView,
    PipelineRunClaimView,
    PipelineRunLatestView,
    PipelineRunsView,
    PipelineRunView,
)
from grow.view.playback import PlaybackContextView
from grow.view.reference import (
    ChangesetAbandonView,
    ChangesetDetailView,
    ChangesetExportView,
    ChangesetPreviewView,
    ChangesetPublishView,
    ChangesetRevertView,
    ChangesetsView,
    EditionDetailView,
    EditionExportView,
    EditionsView,
)
from grow.view.region_map import (
    RegionMapAttachableView,
    RegionMapGenresView,
    RegionMapIndexView,
    RegionMapViewSet,
)
from grow.view.source_difference import SourceDifferencesView
from grow.view.viewset.model.album.AlbumViewSet import AlbumViewSet
from grow.view.viewset.model.artist.ArtistViewSet import ArtistViewSet
from grow.view.viewset.model.criteria.children.genre.GenreViewSet import GenreViewSet
from grow.view.viewset.model.criteria.children.tag.TagViewSet import TagViewSet
from grow.view.viewset.model.play.PlayViewSet import PlayViewSet
from grow.view.viewset.model.playlist.children.criteria.genre.GenrePlaylistViewSet import GenrePlaylistViewSet
from grow.view.viewset.model.playlist.children.criteria.tag.TagPlaylistViewSet import TagPlaylistViewSet
from grow.view.viewset.model.playlist.children.manual.ManualPlaylistViewSet import ManualPlaylistViewSet
from grow.view.viewset.model.playlist.PlaylistViewSet import PlaylistViewSet
from grow.view.viewset.model.song.SongViewSet import SongViewSet

router = routers.DefaultRouter()

# Do not move PlaylistViewSet after GenrePlaylistViewSet or ManualPlaylistViewSet or it will cause confusion
# resolving reverse urls.
router.register(r"artists", ArtistViewSet, basename="artist")
router.register(r"albums", AlbumViewSet, basename="album")
router.register(r"genres", GenreViewSet, basename="genre")
router.register(r"tags", TagViewSet, basename="tag")
router.register(r"playlists", PlaylistViewSet, basename="playlist")
router.register(r"manual-playlists", ManualPlaylistViewSet, basename="manual-playlist")
router.register(r"genre-playlists", GenrePlaylistViewSet, basename="genre-playlist")
router.register(r"tag-playlists", TagPlaylistViewSet, basename="tag-playlist")
router.register(r"plays", PlayViewSet, basename="play")
router.register(r"library/songs", SongViewSet, basename="song")
router.register(r"regions/map", RegionMapViewSet, basename="region-map")

urlpatterns = [
    path("health/", HealthCheckView.as_view(), name="health"),
    path(
        "schema/",
        CachedSchemaView.as_view(),
        name="schema",
    ),
]

urlpatterns += [
    path(f"{settings.API_ROOT_BASE}genres/graph/", ReferenceGraphView.as_view(), name="reference-graph"),
    path(
        f"{settings.API_ROOT_BASE}genres/graph/revision/",
        ReferenceGraphRevisionView.as_view(),
        name="reference-graph-revision",
    ),
    path(
        f"{settings.API_ROOT_BASE}genres/graph/roots/",
        ReferenceGraphRootsView.as_view(),
        name="reference-graph-roots",
    ),
    path(
        f"{settings.API_ROOT_BASE}genres/graph/import-runs/",
        ReferenceGraphImportRunsView.as_view(),
        name="reference-graph-import-runs",
    ),
    path(
        f"{settings.API_ROOT_BASE}genres/graph/restore/",
        ReferenceGraphRestoreView.as_view(),
        name="reference-graph-restore",
    ),
    path(
        f"{settings.API_ROOT_BASE}library/songs/<uuid:song_id>/attributions/",
        SongAttributionsView.as_view(),
        name="song-attributions",
    ),
    path(
        f"{settings.API_ROOT_BASE}library/songs/<uuid:song_id>/attributions/restore/",
        SongAttributionsRestoreView.as_view(),
        name="song-attributions-restore",
    ),
    path(f"{settings.API_ROOT_BASE}playback/context/", PlaybackContextView.as_view(), name="playback-context"),
    path(f"{settings.API_ROOT_BASE}auth/me/", AuthMeView.as_view(), name="auth-me"),
    path(f"{settings.API_ROOT_BASE}reference/changesets/", ChangesetsView.as_view(), name="reference-changesets"),
    path(
        f"{settings.API_ROOT_BASE}reference/changesets/<uuid:uuid>/",
        ChangesetDetailView.as_view(),
        name="reference-changeset",
    ),
    path(
        f"{settings.API_ROOT_BASE}reference/changesets/<uuid:uuid>/preview/",
        ChangesetPreviewView.as_view(),
        name="reference-changeset-preview",
    ),
    path(
        f"{settings.API_ROOT_BASE}reference/changesets/<uuid:uuid>/publish/",
        ChangesetPublishView.as_view(),
        name="reference-changeset-publish",
    ),
    path(
        f"{settings.API_ROOT_BASE}reference/changesets/<uuid:uuid>/abandon/",
        ChangesetAbandonView.as_view(),
        name="reference-changeset-abandon",
    ),
    path(
        f"{settings.API_ROOT_BASE}reference/changesets/<uuid:uuid>/revert/",
        ChangesetRevertView.as_view(),
        name="reference-changeset-revert",
    ),
    path(
        f"{settings.API_ROOT_BASE}reference/changesets/<uuid:uuid>/export/",
        ChangesetExportView.as_view(),
        name="reference-changeset-export",
    ),
    path(f"{settings.API_ROOT_BASE}reference/editions/<str:kind>/", EditionsView.as_view(), name="reference-editions"),
    path(
        f"{settings.API_ROOT_BASE}reference/editions/<str:kind>/<int:number>/",
        EditionDetailView.as_view(),
        name="reference-edition",
    ),
    path(
        f"{settings.API_ROOT_BASE}reference/editions/<str:kind>/<int:number>/export/",
        EditionExportView.as_view(),
        name="reference-edition-export",
    ),
    path(f"{settings.API_ROOT_BASE}curation/lists/", CurationListsView.as_view(), name="curation-lists"),
    path(f"{settings.API_ROOT_BASE}curation/history/", CurationHistoryView.as_view(), name="curation-history"),
    path(f"{settings.API_ROOT_BASE}curation/status/", CurationStatusView.as_view(), name="curation-status"),
    path(f"{settings.API_ROOT_BASE}curation/rules/", CurationRulesView.as_view(), name="curation-rules"),
    path(f"{settings.API_ROOT_BASE}curation/export/", CurationExportView.as_view(), name="curation-export"),
    path(f"{settings.API_ROOT_BASE}curation/review/", CurationReviewView.as_view(), name="curation-review"),
    path(
        f"{settings.API_ROOT_BASE}curation/place-anchorings/resolution/",
        PlaceAnchorResolutionView.as_view(),
        name="curation-place-anchor-resolution",
    ),
    path(
        f"{settings.API_ROOT_BASE}curation/source-differences/",
        SourceDifferencesView.as_view(),
        name="curation-source-differences",
    ),
    path(
        f"{settings.API_ROOT_BASE}curation/wikidata-resolutions/",
        CurationWikidataResolutionsView.as_view(),
        name="curation-wikidata-resolutions",
    ),
    path(
        f"{settings.API_ROOT_BASE}curation/wikidata-items/",
        CurationWikidataItemsView.as_view(),
        name="curation-wikidata-items",
    ),
    path(
        f"{settings.API_ROOT_BASE}curation/genre-alias-targets/",
        GenreAliasTargetsView.as_view(),
        name="genre-alias-targets",
    ),
    path(f"{settings.API_ROOT_BASE}curation/items/", CurationItemsView.as_view(), name="curation-items"),
    path(f"{settings.API_ROOT_BASE}curation/genres/", CurationGenresView.as_view(), name="curation-genres"),
    path(
        f"{settings.API_ROOT_BASE}curation/genres/<str:item_id>/",
        CurationGenreView.as_view(),
        name="curation-genre",
    ),
    path(f"{settings.API_ROOT_BASE}curation/edges/", CurationEdgesView.as_view(), name="curation-edges"),
    path(f"{settings.API_ROOT_BASE}curation/edges/<uuid:uuid>/", CurationEdgeView.as_view(), name="curation-edge"),
    path(
        f"{settings.API_ROOT_BASE}curation/<str:list_name>/entries/",
        CurationEntriesView.as_view(),
        name="curation-entries",
    ),
    path(
        f"{settings.API_ROOT_BASE}curation/<str:list_name>/entries/<uuid:uuid>/",
        CurationEntryView.as_view(),
        name="curation-entry",
    ),
    path(f"{settings.API_ROOT_BASE}genealogy/", GenealogyView.as_view(), name="genealogy"),
    path(f"{settings.API_ROOT_BASE}genealogy/import/", GenealogyImportView.as_view(), name="genealogy-import"),
    path(f"{settings.API_ROOT_BASE}regions/map/", RegionMapIndexView.as_view(), name="region-map-index"),
    path(f"{settings.API_ROOT_BASE}regions/map/genres/", RegionMapGenresView.as_view(), name="region-map-genres"),
    path(
        f"{settings.API_ROOT_BASE}regions/map/attachable/",
        RegionMapAttachableView.as_view(),
        name="region-map-attachable",
    ),
    path(f"{settings.API_ROOT_BASE}pipeline/runs/", PipelineRunsView.as_view(), name="pipeline-runs"),
    path(
        f"{settings.API_ROOT_BASE}pipeline/runs/latest/", PipelineRunLatestView.as_view(), name="pipeline-runs-latest"
    ),
    path(f"{settings.API_ROOT_BASE}pipeline/runs/claim/", PipelineRunClaimView.as_view(), name="pipeline-runs-claim"),
    path(
        f"{settings.API_ROOT_BASE}pipeline/runs/<uuid:uuid>/gold-fingerprints/",
        PipelineGoldFingerprintsView.as_view(),
        name="pipeline-gold-fingerprints",
    ),
    path(
        f"{settings.API_ROOT_BASE}pipeline/runs/<uuid:uuid>/artists-recovery/",
        PipelineArtistsRecoveryView.as_view(),
        name="pipeline-artists-recovery",
    ),
    path(f"{settings.API_ROOT_BASE}pipeline/runs/<uuid:uuid>/", PipelineRunView.as_view(), name="pipeline-run"),
    path(
        f"{settings.API_ROOT_BASE}pipeline/runs/<uuid:uuid>/cancel/",
        PipelineRunCancelView.as_view(),
        name="pipeline-run-cancel",
    ),
    path(f"{settings.API_ROOT_BASE}pipeline/imports/", ImportRunListView.as_view(), name="import-runs"),
    path(f"{settings.API_ROOT_BASE}pipeline/imports/latest/", ImportRunLatestView.as_view(), name="import-runs-latest"),
    path(
        f"{settings.API_ROOT_BASE}pipeline/imports/unresolved-genre-tags/",
        ImportRunUnresolvedGenreTagsView.as_view(),
        name="import-runs-unresolved-genre-tags",
    ),
    path(settings.API_ROOT_BASE, include(router.urls)),
]
