from django.conf import settings
from django.db import models


class GenreGraphImport(models.Model):
    revision = models.UUIDField(primary_key=True)
    mapping = models.JSONField()
    retirements = models.JSONField(default=dict)
    has_initial_assignment_backup = models.BooleanField(default=False)
    curation_exported_on = models.DateTimeField()
    created_on = models.DateTimeField(auto_now_add=True)


class GenreGraphAssignmentBackup(models.Model):
    """Original assignments survive deletion of live catalogue rows."""

    imported = models.ForeignKey(GenreGraphImport, on_delete=models.PROTECT)
    song_uuid = models.UUIDField()
    genre_uuid = models.UUIDField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["imported", "song_uuid"], name="graph_backup_song_unique")]


class GenreClassificationParent(models.Model):
    """A classification edge of the published graph between two canonical genres, projected at publication.

    The graph payload is the source of truth; reading these parents per request would reparse it.
    """

    child = models.ForeignKey(
        settings.CRITERIA_MODEL, on_delete=models.CASCADE, related_name="classification_parent_links"
    )
    parent = models.ForeignKey(
        settings.CRITERIA_MODEL, on_delete=models.CASCADE, related_name="classification_child_links"
    )

    class Meta:
        db_table = "grow_genre_classification_parent"
        constraints = [models.UniqueConstraint(fields=["child", "parent"], name="graph_classification_parent_unique")]
