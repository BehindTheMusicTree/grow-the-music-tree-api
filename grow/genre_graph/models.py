from django.conf import settings
from django.db import models


class GenreGraphImport(models.Model):
    revision = models.UUIDField(primary_key=True)
    mapping = models.JSONField()
    retirements = models.JSONField(default=dict)
    curation_exported_on = models.DateTimeField()
    created_on = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "grow_genre_graph_import"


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


class GenreLocation(models.Model):
    """A direct geographic fact of the published graph about one canonical genre, projected at publication."""

    KINDS = [("origin", "origin"), ("anchor", "anchor")]

    # The unique constraint, led by the genre, indexes it.
    genre = models.ForeignKey(
        settings.CRITERIA_MODEL, on_delete=models.CASCADE, related_name="locations", db_index=False
    )
    kind = models.CharField(max_length=16, choices=KINDS)
    place_id = models.CharField(max_length=255)
    sources = models.JSONField()

    class Meta:
        db_table = "grow_genre_location"
        constraints = [models.UniqueConstraint(fields=["genre", "kind", "place_id"], name="genre_location_unique")]


class GenreRegion(models.Model):
    """A region overview a canonical genre belongs to in the published graph, projected at publication."""

    # The unique constraint, led by the genre, indexes it.
    genre = models.ForeignKey(
        settings.CRITERIA_MODEL, on_delete=models.CASCADE, related_name="region_links", db_index=False
    )
    region = models.ForeignKey(settings.CRITERIA_MODEL, on_delete=models.CASCADE, related_name="+")
    is_inherited = models.BooleanField()

    class Meta:
        db_table = "grow_genre_region"
        constraints = [models.UniqueConstraint(fields=["genre", "region"], name="genre_region_unique")]
