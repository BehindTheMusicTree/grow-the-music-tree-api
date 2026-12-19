from django.db import models


class CriteriaSource(models.TextChoices):
    """
    Who owns a genre row: `PIPELINE` rows come from the pipeline import, while `APP`
    and `ADMIN` rows are curated by hand.
    """

    PIPELINE = "pipeline"
    APP = "app"
    ADMIN = "admin"
