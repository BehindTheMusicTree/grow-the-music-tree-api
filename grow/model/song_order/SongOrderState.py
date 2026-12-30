from django.db import models


class SongOrderState(models.Model):
    ready = models.BooleanField(default=False)
    rebuilt_on = models.DateTimeField(null=True)
    fingerprint = models.CharField(max_length=64, null=True)

    class Meta:
        db_table = "grow_song_order_state"
