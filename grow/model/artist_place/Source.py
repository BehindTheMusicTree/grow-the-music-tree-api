from django.db import models


class Source(models.TextChoices):
    MUSICBRAINZ = "musicbrainz"
    WIKIDATA = "wikidata"
