from django.db import models


class ArtistSelectionCount(models.Model):
    """Credited songs of one artist at one raw grow node (NULL = no attribution), split by playability (#857).

    `restricted` histograms the songs that a region policy can block, keyed by `ArtistSelectionPolicy` id.
    """

    artist_id = models.UUIDField()
    node_id = models.BigIntegerField(null=True)
    catalogue = models.PositiveBigIntegerField()
    attemptable = models.PositiveBigIntegerField()
    restricted = models.JSONField(default=dict)

    class Meta:
        db_table = "grow_artist_selection_count"
        constraints = [
            # Leads with artist_id: one artist's buckets are a single index range.
            models.UniqueConstraint(
                fields=["artist_id", "node_id"], nulls_distinct=False, name="artist_selection_bucket"
            ),
            models.CheckConstraint(
                condition=models.Q(attemptable__lte=models.F("catalogue")), name="artist_selection_playable_range"
            ),
        ]


class ArtistSelectionPolicy(models.Model):
    """Dictionary of normalized region policies that restrict playback; insert-only."""

    policy = models.JSONField()

    class Meta:
        db_table = "grow_artist_selection_policy"
        constraints = [
            models.UniqueConstraint(fields=["policy"], name="artist_selection_policy_value"),
        ]


class ArtistSelectionState(models.Model):
    ready = models.BooleanField(default=False)
    rebuilt_on = models.DateTimeField()
    fingerprint = models.CharField(max_length=64)

    class Meta:
        db_table = "grow_artist_selection_state"
