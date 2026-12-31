from django.db import models

from .Source import Source


class Relationship(models.TextChoices):
    BIRTH = "birth"
    FORMATION = "formation"
    BEGIN = "begin"
    BASE = "base"
    WORK = "work"


RELATIONSHIPS_BY_SOURCE: dict[str, frozenset[str]] = {
    Source.MUSICBRAINZ: frozenset({Relationship.BIRTH, Relationship.FORMATION, Relationship.BEGIN, Relationship.BASE}),
    Source.WIKIDATA: frozenset({Relationship.BIRTH, Relationship.FORMATION, Relationship.WORK}),
}
