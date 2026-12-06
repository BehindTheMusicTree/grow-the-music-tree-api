from django.conf import settings
from django.db import models


class GenreGraphImport(models.Model):
    revision = models.UUIDField(primary_key=True)
    mapping = models.JSONField()
    retirements = models.JSONField(default=dict)
    has_initial_assignment_backup = models.BooleanField(default=False)
    curation_exported_on = models.DateTimeField()
    created_on = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "grow_genre_graph_import"


class GenreGraphAssignmentBackup(models.Model):
    """Original assignments survive deletion of live catalogue rows."""

    imported = models.ForeignKey(GenreGraphImport, on_delete=models.PROTECT)
    song_uuid = models.UUIDField()
    genre_uuid = models.UUIDField(null=True)

    class Meta:
        db_table = "grow_genre_graph_assignment_backup"
        constraints = [models.UniqueConstraint(fields=["imported", "song_uuid"], name="graph_backup_song_unique")]


class GenreClassificationParent(models.Model):
    """A classification or succession edge of the published graph between two canonical genres, projected at publication.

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


class GenreClosure(models.Model):
    """A graph access row between two canonical genres, keyed by the ancestor's playlist, projected at publication.

    Summaries read the closures of selected playlists per request; joining the raw access, node and genre tables
    there cost milliseconds of planning per request and misplanned large closures.
    """

    # The unique constraint, led by the playlist, indexes it.
    playlist = models.ForeignKey("grow.CriteriaPlaylist", on_delete=models.CASCADE, related_name="+", db_index=False)
    ancestor = models.ForeignKey(settings.CRITERIA_MODEL, on_delete=models.CASCADE, related_name="+")
    scope = models.CharField(max_length=16)
    descendant = models.ForeignKey(settings.CRITERIA_MODEL, on_delete=models.CASCADE, related_name="+", db_index=False)

    class Meta:
        db_table = "grow_genre_closure"
        constraints = [
            models.UniqueConstraint(fields=["playlist", "scope", "descendant"], name="genre_closure_unique"),
        ]
