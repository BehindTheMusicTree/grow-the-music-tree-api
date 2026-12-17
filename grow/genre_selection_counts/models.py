from django.db import models


class GenreSelectionCount(models.Model):
    """Direct raw grow attribution, including inactive nodes; NULL means no attribution."""

    node_id = models.BigIntegerField(null=True)
    catalogue = models.PositiveBigIntegerField()
    unknown_playable = models.PositiveBigIntegerField()
    default_playable = models.PositiveBigIntegerField()

    class Meta:
        db_table = "grow_genre_selection_count"
        constraints = [
            models.UniqueConstraint(fields=["node_id"], nulls_distinct=False, name="genre_selection_node"),
            models.CheckConstraint(
                condition=models.Q(default_playable__lte=models.F("unknown_playable"))
                & models.Q(unknown_playable__lte=models.F("catalogue")),
                name="genre_selection_playable_range",
            ),
        ]


class GenreSelectionAdjustment(models.Model):
    node_id = models.BigIntegerField(null=True)
    country = models.CharField(max_length=2)
    adjustment = models.BigIntegerField()

    class Meta:
        db_table = "grow_genre_selection_adjustment"
        constraints = [
            models.UniqueConstraint(
                fields=["node_id", "country"], nulls_distinct=False, name="genre_selection_country"
            ),
        ]
        # Global reads select one country before joining nodes; the key above leads with node_id.
        indexes = [
            models.Index(fields=["country"], name="genre_adj_country_lookup"),
        ]


class GenreSelectionState(models.Model):
    ready = models.BooleanField(default=False)
    rebuilt_on = models.DateTimeField()
    fingerprint = models.CharField(max_length=64)

    class Meta:
        db_table = "grow_genre_selection_state"
