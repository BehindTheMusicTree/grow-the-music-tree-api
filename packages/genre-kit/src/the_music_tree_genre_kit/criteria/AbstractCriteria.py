from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.db import IntegrityError, models
from django.db.models import QuerySet
from django.utils.translation import gettext as _
from the_music_tree_api_kit.base.save_context import SaveContext
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_api_kit.exception.validation.FieldValidationErrorCode import FieldValidationErrorCode
from the_music_tree_api_kit.field.AppCharField import AppCharField
from the_music_tree_api_kit.field.foreign_key.AppForeignKey import AppForeignKey
from the_music_tree_api_kit.field.foreign_key.PrivateForeignKey import PrivateForeignKey
from the_music_tree_api_kit.private_unique_resource.PrivateUniqueResource import PrivateUniqueResource

from ..base.constraint_violation import constraint_violated
from .CriteriaTreeName import CriteriaTreeName
from .Fields import Fields
from .type.CriteriaType import CriteriaType


class AbstractCriteria(PrivateUniqueResource):
    """
    Owns the pure tree-structure fields and behavior for criteria (name,
    parent/root, tree constraints/indexes). Non-tree concerns
    (uploaded tracks, playlists, etc.) are layered in by concrete subclasses.
    """

    _name = AppCharField(max_length=settings.CRITERIA_NAME_LEN_MAX, db_column=Fields.NAME_PUBLIC)
    parent: AbstractCriteria | None = PrivateForeignKey(
        "self", on_delete=models.SET_NULL, null=True, related_name=Fields.CHILDREN
    )  # type: ignore

    tree_name = models.CharField(max_length=16, choices=CriteriaTreeName.choices, default=CriteriaTreeName.GLOBAL)

    root: AbstractCriteria = PrivateForeignKey("self", on_delete=models.DO_NOTHING, related_name=Fields.DESCENDANTS)  # type: ignore

    type = AppForeignKey(CriteriaType, on_delete=models.CASCADE)

    summary = models.TextField(null=True, blank=True, db_column=Fields.SUMMARY)

    class Meta:
        abstract = True

    if TYPE_CHECKING:
        descendants: QuerySet[AbstractCriteria]
        children: QuerySet[AbstractCriteria]

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_root(self) -> bool:
        return not self.parent

    def primary_ascendants(self) -> dict[Any, tuple[AbstractCriteria, int]]:
        """Every criteria reachable upward through `parent`, keyed by pk, with its degree (1 for the parent)."""
        found: dict[Any, tuple[AbstractCriteria, int]] = {}
        node: AbstractCriteria = self
        degree = 0
        while node.parent:
            degree += 1
            node = node.parent
            if node.pk == self.pk or node.pk in found:
                raise ValueError(f"Cycle detected in criteria parents at {self.pk!r}")
            found[node.pk] = (node, degree)
        return found

    @property
    def descendant_list(self) -> list[AbstractCriteria]:
        """
        Get all descendants of this criteria using the lineage system.
        This is more efficient than recursive traversal as it uses the pre-computed relationships.

        Returns:
            A list of all descendant criteria
        """
        return list(self.descendants.all())

    def __str__(self) -> str:
        parent_str = f"{Fields.PARENT}: {self.parent.name}" if self.parent else f"[no {Fields.PARENT}]"
        created_on_str = f"{Fields.CREATED_ON}: {self.created_on}"
        updated_on_str = f"{Fields.UPDATED_ON}: {self.updated_on}"

        return f"{self.uuid} | {self.name} | {parent_str} | {created_on_str} | {updated_on_str}"

    def _set_root(self):
        current_root = getattr(self, f"{Fields.ROOT}", None)
        new_root = self.parent.root if self.parent else self

        new_root_pk = None
        if not new_root:
            new_root_pk = self.pk
        elif current_root != new_root:
            new_root_pk = new_root.pk

        if new_root_pk:
            self.root_id = new_root_pk
            return True
        return False

    def _prepare_save(self, ctx: SaveContext) -> dict:
        self._set_uuid_if_necessary()
        root_has_changed = self._set_root()
        if not self._state.adding and root_has_changed:
            ctx.add_modified_field(f"{Fields.ROOT}_id")
        return ctx.kwargs

    def save(self, *args: Any, **kwargs: Any) -> None:
        try:
            super().save(*args, **kwargs)
        except IntegrityError as e:
            if constraint_violated(e, "non_empty_name"):
                raise AppValidationException(
                    field_name=Fields.NAME_PUBLIC,
                    message=_("Name cannot be empty"),
                    field_validation_error_code=FieldValidationErrorCode.NAME_EMPTY,
                )
            if constraint_violated(e, "unique_name_per_user"):
                raise AppValidationException(
                    field_name=Fields.NAME_PUBLIC,
                    message=_(f'The name "{self.name}" is already used'),
                    field_validation_error_code=FieldValidationErrorCode.NAME_DUPLICATE,
                )
            # Let other database integrity errors propagate to be handled as system errors
            raise

    def is_descendant_of(self, other_criteria: AbstractCriteria) -> bool:
        """
        Whether `other_criteria` is reachable upward through `parent`. Compares by pk, not `==`:
        Django's Model.__eq__ also requires `_meta.concrete_model` to match, which fails across
        MTI subtypes (e.g. a Genre instance vs. base Criteria rows).
        """
        model = type(self)._meta.get_field(Fields.PARENT).related_model
        visited: set[Any] = {self.pk}
        parent_id = model._default_manager.filter(pk=self.pk).values_list(Fields.PARENT, flat=True).first()
        while parent_id is not None and parent_id not in visited:
            if parent_id == other_criteria.pk:
                return True
            visited.add(parent_id)
            parent_id = model._default_manager.filter(pk=parent_id).values_list(Fields.PARENT, flat=True).first()
        return False
