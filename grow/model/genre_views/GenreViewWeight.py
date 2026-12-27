from django.db import models


class GenreViewWeight(models.Model):
    """Views of the playable songs assigned directly to a genre, maintained by statement triggers on `grow_song`."""

    # Scalar key keeps collector/FK cascade ordering out of projection maintenance.
    genre_id = models.UUIDField(primary_key=True)
    views_count = models.BigIntegerField()

    class Meta:
        db_table = "grow_genre_view_weight"
