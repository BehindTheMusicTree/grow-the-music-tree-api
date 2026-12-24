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


# The closure scope of classification and succession, projected locally: not a `GraphScope` of the kit.
CLASSIFICATION_SCOPE = "classification"


class ClassificationEdgeType(models.TextChoices):
    CLASSIFICATION = "classification"
    SUCCESSION = "succession"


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
    type = models.CharField(
        max_length=16,
        choices=ClassificationEdgeType.choices,
        db_default=ClassificationEdgeType.CLASSIFICATION,
    )

    class Meta:
        db_table = "grow_genre_classification_parent"
        constraints = [
            models.UniqueConstraint(fields=["child", "parent"], name="graph_classification_parent_unique"),
            models.CheckConstraint(
                condition=models.Q(type__in=ClassificationEdgeType.values), name="graph_classification_parent_type"
            ),
        ]


class GenreClassificationRoot(models.Model):
    """A declared root of the published graph (`globalRoots` and World music) bound to a canonical genre.

    A genre's classification root is the only one of these whose classification closure holds it.
    """

    genre = models.OneToOneField(settings.CRITERIA_MODEL, on_delete=models.CASCADE, primary_key=True, related_name="+")

    class Meta:
        db_table = "grow_genre_classification_root"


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
        indexes = [
            # A genre's root is read from its side: through the unique index, Postgres reads every closure of the
            # declared roots and filters them.
            models.Index(
                fields=["descendant"],
                condition=models.Q(scope=CLASSIFICATION_SCOPE),
                name="genre_closure_classified_idx",
            ),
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
