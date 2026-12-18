from django.db import models


class CriteriaTreeName(models.TextChoices):
    """Which tree a criteria belongs to."""

    GLOBAL = "global"
    REGIONAL = "regional"
