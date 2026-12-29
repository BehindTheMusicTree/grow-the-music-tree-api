from django.db import models
from django.db.models.lookups import GreaterThan, LessThanOrEqual

from grow.song_order.keys import TITLE_INDEX_MAX_BYTES


def _title_bytes() -> models.Func:
    return models.Func("title", function="OCTET_LENGTH", output_field=models.IntegerField())


class SongOrder(models.Model):
    """One exact sort key per song, independent of graph membership and artist credits."""

    # The rebuild replaces the table; Django still collects rows on ORM song deletion.
    song = models.OneToOneField(
        "grow.Song", on_delete=models.CASCADE, primary_key=True, db_constraint=False, related_name="+"
    )
    title = models.TextField()
    album_year = models.SmallIntegerField(null=True)

    class Meta:
        db_table = "grow_song_order"
        indexes = [
            models.Index(
                fields=["title", "song"],
                condition=models.Q(LessThanOrEqual(_title_bytes(), TITLE_INDEX_MAX_BYTES)),
                name="grow_song_order_title_idx",
            ),
            # Keep long titles accessible without making the indexed key larger or changing its collation.
            models.Index(
                fields=["song"],
                condition=models.Q(GreaterThan(_title_bytes(), TITLE_INDEX_MAX_BYTES)),
                name="grow_song_order_long_title_idx",
            ),
            models.Index(fields=["album_year", "song"], name="grow_song_order_year_idx"),
        ]
