from django.db import models
from django.utils import timezone

from grow.bulk_import.ImportAttempt import ImportAttempt


class WorkerJob(models.Model):
    class Kind(models.TextChoices):
        IMPORT = "import"
        SONG_SEARCH = "song_search"
        ARTIST_SONG = "artist_song"
        STAGING_PURGE = "staging_purge"

    class State(models.TextChoices):
        PENDING = "pending"
        DISPATCHED = "dispatched"
        SUCCEEDED = "succeeded"
        FAILED = "failed"

    class Phase(models.TextChoices):
        APPLY = "apply"
        FINALIZE = "finalize"

    kind = models.CharField(max_length=16, choices=Kind.choices)
    state = models.CharField(max_length=10, choices=State.choices, default=State.PENDING)
    import_attempt = models.OneToOneField(ImportAttempt, null=True, on_delete=models.CASCADE)
    phase = models.CharField(max_length=8, choices=Phase.choices, null=True)
    queued_at = models.DateTimeField(default=timezone.now)
    original_job_id = models.BigIntegerField(null=True)
    dispatch_count = models.PositiveIntegerField(default=0)
    dispatched_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    reason = models.CharField(max_length=48, blank=True)

    class Meta:
        db_table = "grow_worker_job"
        indexes = [models.Index(fields=["state", "queued_at", "id"], name="grow_worker_job_queue")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        kind="import",
                        import_attempt__isnull=False,
                        phase__isnull=False,
                        phase__in=("apply", "finalize"),
                    )
                    | models.Q(
                        kind__in=("song_search", "artist_song", "staging_purge"),
                        import_attempt__isnull=True,
                        phase__isnull=True,
                    )
                ),
                name="grow_worker_job_shape",
            ),
            models.UniqueConstraint(
                fields=["kind"],
                condition=models.Q(state="pending", import_attempt__isnull=True),
                name="grow_worker_job_one_pending_maintenance",
            ),
        ]
