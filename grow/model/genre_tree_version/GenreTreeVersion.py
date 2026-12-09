from uuid import UUID

from django.db import models


class GenreTreeVersion(models.Model):
    """Singleton whose token DB triggers regenerate on every write to a table the genre tree serializes."""

    token = models.UUIDField()
    # Regenerated only by writes to the published graph and the canonical genre rows the closures map onto it.
    closure_token = models.UUIDField()

    class Meta:
        db_table = "grow_genre_tree_version"

    @classmethod
    def current_token(cls) -> UUID:
        return cls.objects.values_list("token", flat=True).get(pk=1)

    @classmethod
    def current_tokens(cls) -> tuple[UUID, UUID]:
        return cls.objects.values_list("token", "closure_token").get(pk=1)

    @classmethod
    def current_closure_token(cls) -> UUID:
        return cls.objects.values_list("closure_token", flat=True).get(pk=1)
