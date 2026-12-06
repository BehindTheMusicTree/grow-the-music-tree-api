from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from grow.artist.bulk_import.ArtistImportStaging import ArtistImportStaging
from grow.bulk_import.BulkImportDeletion import BulkImportDeletion
from grow.bulk_import.BulkImportRun import GENRE_GRAPH_KIND, GENRE_TREES_KIND, BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt, ImportReceipt
from grow.bulk_import.merge_lock import IMPORT_LOCK_KEY
from grow.bulk_import.staging_partitions import delete_run_rows
from grow.genre_graph.bulk_import.GenreGraphImportPayload import GenreGraphImportPayload
from grow.genre_tree.bulk_import.GenreTreeImportPayload import GenreTreeImportPayload
from grow.model.import_run.ImportRun import ImportRun
from grow.region_map.bulk_import.RegionMapFileStaging import RegionMapFileStaging
from grow.track.bulk_import.SongAssignmentStaging import SongAssignmentStaging
from grow.track.bulk_import.SongImportStaging import SongImportStaging
from grow.workload.consumer import try_lock
from grow.workload.queue import request_maintenance
from grow.workload.WorkerJob import WorkerJob

STAGING = {
    ImportRun.Kind.SONGS: (SongImportStaging, SongAssignmentStaging),
    ImportRun.Kind.ARTISTS: (ArtistImportStaging,),
    ImportRun.Kind.REGION_MAP: (RegionMapFileStaging,),
    GENRE_TREES_KIND: (GenreTreeImportPayload,),
    GENRE_GRAPH_KIND: (GenreGraphImportPayload,),
}


class Command(BaseCommand):
    help = "Discard one failed import's retained staging; default is dry run. Never discards committed data."

    def add_arguments(self, parser):
        parser.add_argument("run_id", type=int)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, run_id: int, apply: bool, **options):
        if connection.vendor != "postgresql" or settings.GROW_BACKGROUND_BACKEND != "postgres":
            raise CommandError("Discard requires the durable PostgreSQL backend")
        with try_lock(IMPORT_LOCK_KEY, run_id) as held, transaction.atomic():
            if not held or ImportReceipt.objects.filter(pk=run_id).exists():
                raise CommandError("Import is live or has applied data")
            run = BulkImportRun.objects.select_for_update().filter(pk=run_id, committed_on__isnull=False).first()
            attempt = ImportAttempt.objects.filter(run_id=run_id).order_by("-attempt").first()
            if run is None or run.kind not in STAGING or attempt is None or attempt.state != ImportAttempt.State.FAILED:
                raise CommandError("No failed committed run with retained staging")
            if WorkerJob.objects.filter(
                import_attempt__run_id=run_id, state__in=(WorkerJob.State.PENDING, WorkerJob.State.DISPATCHED)
            ).exists():
                raise CommandError("Import still has executable work")
            if apply:
                delete_run_rows(STAGING[run.kind], run_id)
                BulkImportDeletion.objects.filter(run_id=run_id).delete()
                run.delete()
                request_maintenance(WorkerJob.Kind.STAGING_PURGE)
        self.stdout.write(f"run={run_id} {'staging discarded' if apply else 'eligible for discard; nothing changed'}")
