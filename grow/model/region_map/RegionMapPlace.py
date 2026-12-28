from django.db import models


class RegionMapPlace(models.Model):
    """An identifier the pipeline accepts as a genre origin and the current place it names, from the `places.json` of
    the latest region map import. Server-side only: unlike the index it is never served. Empty when the latest import
    carried none."""

    identifier = models.TextField(primary_key=True)
    place_id = models.TextField()

    class Meta:
        db_table = "grow_region_map_place"
