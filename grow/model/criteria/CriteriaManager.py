from typing import TYPE_CHECKING, Any, TypeVar

from the_music_tree_genre_kit.criteria.AbstractCriteriaManager import AbstractCriteriaManager

if TYPE_CHECKING:
    from django.db import models

    from .Criteria import Criteria

T = TypeVar("T", bound="Criteria")


class CriteriaManager(AbstractCriteriaManager[T]):
    """Grow's criteria are one canonical graph: every row is in the single scope."""

    model: type[T]

    def _scope_key(self, instance: T) -> None:
        return None

    def _scope_queryset(self, scope_key: Any) -> models.QuerySet[T]:
        return self.all()

    def get_or_create_named(self, name: str, request: Any) -> T:
        return self.get_or_create(name=name)[0]
