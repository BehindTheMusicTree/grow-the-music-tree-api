from django.db import models


class ImportRun(models.Model):
    """One data import by the nightly pipeline, for the admin freshness page. Admin manual imports aren't recorded."""

    class Kind(models.TextChoices):
        # No writer since the legacy tree import was removed (#756): kept until the frontend stops reading them.
        GLOBAL_TREE = "global_tree"
        REGIONAL_TREE = "regional_tree"
        GENRE_GRAPH = "genre_graph"
        SONGS = "songs"
        ARTISTS = "artists"
        UNRESOLVED_GENRE_TAGS = "unresolved_genre_tags"
        GENEALOGY = "genealogy"
        REGION_MAP = "region_map"

    kind = models.TextField(choices=Kind.choices)
    imported_on = models.DateTimeField(auto_now_add=True)
    count = models.PositiveIntegerField()
    skipped_count = models.PositiveIntegerField(null=True)
    # Bulk merges only: `[{label, rowcount, ms}]` per SQL step, kept so merge cost can be compared across runs.
    step_timings = models.JSONField(null=True)

    class Meta:
        db_table = "grow_import_run"
        indexes = [models.Index(fields=["kind", "-imported_on"], name="grow_import_run_kind_idx")]
