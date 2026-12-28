from typing import Any
from uuid import UUID

from django.db import connection
from django.db.models import Model
from the_music_tree_genre_graph import GraphValidationError
from the_music_tree_genre_kit.genre_graph.models import (
    GenreGraphAssignmentState,
    GenreGraphAttribution,
    GenreGraphAttributionEvidence,
    GenreGraphAttributionRevision,
    GenreGraphDataset,
    GenreGraphEvidence,
    GenreGraphRevision,
)
from the_music_tree_genre_kit.genre_graph.statistics import analyze_changed_tables

from grow.artist_selection_counts.models import ArtistSelectionCount, ArtistSelectionPolicy, ArtistSelectionState
from grow.bulk_import.analyze import analyze
from grow.bulk_import.lifecycle import execute_merge
from grow.bulk_import.progress import report_step
from grow.genre_graph.bulk_import.GenreGraphImportPayload import GenreGraphImportPayload
from grow.genre_graph.models import (
    GenreClassificationParent,
    GenreClassificationRoot,
    GenreClosure,
    GenreGraphImport,
    GenreLocation,
    GenreRegion,
)
from grow.genre_graph.service import GraphPublicationStats, import_reference_graph
from grow.genre_selection_counts.models import GenreSelectionAdjustment, GenreSelectionCount
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.Criteria import Criteria
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.curation.CurationSyncState import CurationSyncState
from grow.model.genre_catalogue.GenreCatalogueCount import GenreCatalogueCount
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.genre_views.GenreViewWeight import GenreViewWeight
from grow.model.import_run.ImportRun import ImportRun
from grow.model.song.Song import Song

GRAPH_REVISION_MODELS = (
    Criteria,
    Genre,
    CurationSyncState,
    CurationReviewItem,
    GenreTreeVersion,
    GenreGraphImport,
    GenreLocation,
    GenreRegion,
    GenreGraphDataset,
    GenreGraphRevision,
    GenreClassificationParent,
    GenreClassificationRoot,
    GenreClosure,
)
ASSIGNMENT_MODELS = (GenreSelectionCount, GenreSelectionAdjustment)
ARTIST_ASSIGNMENT_MODELS = (ArtistSelectionCount, ArtistSelectionPolicy, ArtistSelectionState)
KIT_ASSIGNMENT_MODELS = (
    GenreGraphEvidence,
    GenreGraphAttribution,
    GenreGraphAttributionEvidence,
    GenreGraphAttributionRevision,
    GenreGraphAssignmentState,
)
SONG_PROJECTION_MODELS = (Song, GenreCatalogueCount, GenreViewWeight)


def merge_reference_graph_import_run(
    run_id: int, user_id: int | None, record: bool, attempt_id: int | None = None
) -> dict[str, Any]:
    """
    Imports the run's reference graph with `import_reference_graph`, which re-checks the expected revision and every
    binding under its locks: the request-time checks are only a fast failure. Validation errors reach the status
    endpoint as `GraphValidationError: <message>` (a stale revision as `GraphRevisionConflict: ...`).
    A pipeline import (`record`) also adds a `genre_graph` `ImportRun` for the freshness page, unchanged graph included:
    then every node counts as skipped.
    """
    return execute_merge(
        run_id,
        attempt_id,
        GenreGraphImportPayload,
        lambda: _merge(run_id, record),
        public_errors=(GraphValidationError,),
    )


def _merge(run_id: int, record: bool) -> dict[str, Any]:
    body = GenreGraphImportPayload.objects.get(run_id=run_id).payload
    expected = body["expected_revision"]
    stats = GraphPublicationStats()
    dataset = import_reference_graph(
        payload=body["graph"],
        mapping=body["mapping"],
        expected_revision=UUID(expected) if expected is not None else None,
        curation_exported_on=body["graph"].get("curationExportedOn"),
        retirements=body.get("retirements"),
        publication_stats=stats,
    )
    unchanged = stats.unchanged
    if record:
        count = len(body["graph"]["nodes"])
        ImportRun.objects.create(
            kind=ImportRun.Kind.GENRE_GRAPH, count=count, skipped_count=count if unchanged else None
        )
    if not unchanged:
        models: list[type[Model]] = list(GRAPH_REVISION_MODELS)
        if expected is None:
            models.extend((*ASSIGNMENT_MODELS, *ARTIST_ASSIGNMENT_MODELS, *KIT_ASSIGNMENT_MODELS))
        elif stats.retired_song_candidates:
            models.extend(ASSIGNMENT_MODELS)
        if stats.songs_changed:
            models.extend(SONG_PROJECTION_MODELS if expected is None else SONG_PROJECTION_MODELS[1:])
        with report_step("analyze"):
            analyze(models)
            if expected is not None:
                changes = {model._meta.db_table: stats.retired_song_candidates for model in ARTIST_ASSIGNMENT_MODELS}
                changes[Song._meta.db_table] = stats.songs_changed
                with connection.cursor() as cursor:
                    analyze_changed_tables(cursor, changes)
    return {"revision": str(dataset.revision), "membership_revision": str(dataset.membership_revision)}
