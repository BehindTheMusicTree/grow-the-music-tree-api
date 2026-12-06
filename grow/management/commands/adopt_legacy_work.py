from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, models, transaction
from django.utils import timezone
from django_q.models import Task
from rest_framework.exceptions import ValidationError

from grow.artist.bulk_import.ArtistImportStaging import ArtistImportStaging
from grow.bulk_import.BulkImportRun import GENRE_GRAPH_KIND, GENRE_TREES_KIND, BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt, ImportReceipt
from grow.bulk_import.lifecycle import queue_attempt
from grow.bulk_import.manifests import require_staged_parts_present
from grow.bulk_import.merge_lock import IMPORT_LOCK_KEY
from grow.bulk_import.progress import TERMINAL_STATES
from grow.genre_graph.bulk_import.GenreGraphImportPayload import GenreGraphImportPayload
from grow.genre_tree.bulk_import.GenreTreeImportPayload import GenreTreeImportPayload
from grow.model.artist_song.ArtistSongState import ArtistSongState
from grow.model.import_run.ImportRun import ImportRun
from grow.model.song_search.SongSearchState import SongSearchState
from grow.region_map.bulk_import.RegionMapFileStaging import RegionMapFileStaging
from grow.track.bulk_import.contract import require_committable_run
from grow.workload.consumer import WORKER_LOCK, import_handlers, try_lock
from grow.workload.queue import request_maintenance
from grow.workload.WorkerJob import WorkerJob


def staging_present(run: BulkImportRun) -> bool:
    if run.kind == GENRE_GRAPH_KIND:
        return GenreGraphImportPayload.objects.filter(run_id=run.pk).exists()
    if run.kind == GENRE_TREES_KIND:
        return GenreTreeImportPayload.objects.filter(run_id=run.pk).exists()
    if run.kind == ImportRun.Kind.REGION_MAP:
        return RegionMapFileStaging.objects.filter(run_id=run.pk).count() == 3
    try:
        require_committable_run(run)
        if run.kind == ImportRun.Kind.ARTISTS:
            if run.expected_parts is not None:
                require_staged_parts_present(run, {"artists": (ArtistImportStaging, run.expected_parts["artists"])})
            elif run.mode == BulkImportRun.Mode.DELTA:
                # Legacy empty delta and lost unlogged staging are indistinguishable without a manifest.
                return ArtistImportStaging.objects.filter(run_id=run.pk).exists()
            if run.mode == BulkImportRun.Mode.FULL:
                return ArtistImportStaging.objects.filter(run_id=run.pk).exists()
    except ValidationError, KeyError:
        return False
    return True


@contextmanager
def lock_legacy_run(run_id: int) -> Iterator[bool]:
    # Fence a straggling legacy message until the adoption transaction is visible to that session.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", [IMPORT_LOCK_KEY, run_id])
        (held,) = cursor.fetchone()
        yield held


def recorded_task(attempt: ImportAttempt, handler: Callable[..., Any]) -> Task | None:
    return next(
        (
            task
            for task in Task.objects.filter(
                group=attempt.task_id, func=f"{handler.__module__}.{handler.__name__}"
            ).order_by("-stopped")
            if (task.kwargs or {}).get("attempt_id") == attempt.pk
        ),
        None,
    )


class Command(BaseCommand):
    help = "Inventory or adopt committed work from the legacy queue after fencing all old producers and workers."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument(
            "--legacy-stopped", action="store_true", help="Confirm legacy producers and workers are fenced"
        )

    def handle(self, *args, apply: bool, legacy_stopped: bool, **options):
        if connection.vendor != "postgresql" or (apply and not legacy_stopped):
            raise CommandError("Adoption requires PostgreSQL, and --apply requires --legacy-stopped")
        if apply and settings.GROW_BACKGROUND_BACKEND != "postgres":
            raise CommandError("Apply requires GROW_BACKGROUND_BACKEND=postgres")
        counts = Counter()
        unresolved = []
        handlers = import_handlers()
        with try_lock(WORKER_LOCK, 0) as leader, transaction.atomic():
            if not leader:
                raise CommandError("Stop the durable consumer before adoption")
            run_ids = list(
                BulkImportRun.objects.filter(committed_on__isnull=False)
                .order_by("committed_on", "pk")
                .values_list("pk", flat=True)
            )
            for run_id in run_ids:
                with lock_legacy_run(run_id) as held:
                    if not held:
                        unresolved.append(run_id)
                        continue
                    run = BulkImportRun.objects.select_for_update().filter(pk=run_id).first()
                    if run is None:
                        continue  # The legacy worker cleaned it before we took the lock; check history below.
                    attempt = (
                        ImportAttempt.objects.select_for_update().filter(run_id=run_id).order_by("-attempt").first()
                    )
                    if attempt is None or run.kind not in handlers or attempt.kind != run.kind:
                        unresolved.append(run_id)
                        continue
                    if WorkerJob.objects.filter(import_attempt=attempt).exists():
                        counts["already accounted"] += 1
                        continue
                    receipt = ImportReceipt.objects.filter(pk=run.pk).first()
                    task = recorded_task(attempt, handlers[run.kind])
                    if attempt.state in {ImportAttempt.State.FAILED, ImportAttempt.State.SUCCEEDED}:
                        if receipt:
                            unresolved.append(run.pk)
                        else:
                            counts["terminal"] += 1
                        continue
                    if task is not None and not receipt:
                        if task.success:
                            unresolved.append(run.pk)
                        else:
                            counts["recorded failure"] += 1
                            if apply:
                                ImportAttempt.objects.filter(pk=attempt.pk).update(
                                    state=ImportAttempt.State.FAILED,
                                    finished_at=timezone.now(),
                                    error="Legacy import failed; inspect worker logs",
                                )
                        continue
                    if (task is not None and not task.success) or (not receipt and not staging_present(run)):
                        unresolved.append(run_id)
                        continue
                    phase = WorkerJob.Phase.FINALIZE if receipt else WorkerJob.Phase.APPLY
                    counts[f"{phase}:{run.kind}"] += 1
                    if not apply:
                        continue
                    if attempt.state != ImportAttempt.State.QUEUED:
                        ImportAttempt.objects.filter(pk=attempt.pk).update(
                            state=ImportAttempt.State.INTERRUPTED,
                            data_applied=receipt is not None,
                            result=receipt.result if receipt else None,
                            finished_at=timezone.now(),
                            error="Legacy worker stopped; adopted for durable delivery",
                        )
                        attempt = queue_attempt(run)
                    BulkImportRun.objects.filter(pk=run.pk).update(started_on=None)
                    WorkerJob.objects.create(
                        kind=WorkerJob.Kind.IMPORT,
                        import_attempt=attempt,
                        phase=phase,
                        queued_at=run.committed_on,
                        reason="adopted_legacy",
                    )
            newer = ImportAttempt.objects.filter(
                run_id=models.OuterRef("run_id"), attempt__gt=models.OuterRef("attempt")
            )
            missing_staging = (
                ImportAttempt.objects.filter(kind__in=handlers)
                .exclude(state__in=TERMINAL_STATES)
                .exclude(run_id__in=BulkImportRun.objects.values("pk"))
                .filter(~models.Exists(newer))
            )
            for attempt in missing_staging:
                with lock_legacy_run(attempt.run_id) as held:
                    if not held:
                        unresolved.append(attempt.run_id)
                        continue
                    attempt.refresh_from_db()
                    if attempt.state in TERMINAL_STATES or WorkerJob.objects.filter(import_attempt=attempt).exists():
                        continue
                    receipt = ImportReceipt.objects.filter(pk=attempt.run_id).first()
                    task = recorded_task(attempt, handlers[attempt.kind])
                    failed = task is not None and not task.success
                    if receipt is None and not failed:
                        unresolved.append(attempt.run_id)
                        continue
                    counts["recorded failure" if failed else "cleaned receipt"] += 1
                    if apply:
                        ImportAttempt.objects.filter(pk=attempt.pk).update(
                            state=ImportAttempt.State.FAILED if failed else ImportAttempt.State.SUCCEEDED,
                            finished_at=timezone.now(),
                            error="Legacy import failed; inspect worker logs" if failed else None,
                            data_applied=receipt is not None,
                            result=receipt.result if receipt else None,
                        )
            if apply and not unresolved:
                if not SongSearchState.load().ready:
                    request_maintenance(WorkerJob.Kind.SONG_SEARCH)
                if not ArtistSongState.load().ready:
                    request_maintenance(WorkerJob.Kind.ARTIST_SONG)
                request_maintenance(WorkerJob.Kind.STAGING_PURGE)
            if unresolved:
                raise CommandError(f"Unresolved committed runs (no changes applied): {', '.join(map(str, unresolved))}")
        for kind, count in sorted(counts.items()):
            self.stdout.write(f"{kind}={count}")
        self.stdout.write("adoption applied" if apply else "dry run; nothing written")
