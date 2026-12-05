import uuid

import pytest
from django.utils import timezone

from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.bulk_import.lifecycle import execute_merge, queue_attempt
from grow.model.import_run.ImportRun import ImportRun
from grow.track.bulk_import.SongImportStaging import SongImportStaging

pytestmark = pytest.mark.django_db


def stage(run_id):
    SongImportStaging.objects.create(
        run_id=run_id, part=0, musicbrainz_recording_id=uuid.uuid4(), title="t", artist="a", genre_name=None
    )


def test_cleanup_removes_the_run_and_orphaned_rows_and_times_the_drop():
    run = BulkImportRun.objects.create(kind=ImportRun.Kind.SONGS, committed_on=timezone.now())
    stage(run.pk)
    stage(run.pk + 1000)  # left by a killed cleanup: its run is gone
    live = BulkImportRun.objects.create(kind=ImportRun.Kind.SONGS)
    stage(live.pk)
    attempt = queue_attempt(run)

    execute_merge(run.pk, attempt.pk, SongImportStaging, lambda: {"imported": 0})

    attempt.refresh_from_db()
    steps = {step["label"]: step for step in attempt.completed_steps}
    assert steps.keys() >= {"cleanup", "drop_staging"}
    assert steps["drop_staging"]["rowcount"] == 1  # the orphan; cleanup deleted the run's own row
    assert list(SongImportStaging.objects.values_list("run_id", flat=True)) == [live.pk]
