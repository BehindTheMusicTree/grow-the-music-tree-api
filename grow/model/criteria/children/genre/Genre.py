from django.conf import settings
from django.db import models
from the_music_tree_api_kit.commons_image.CommonsImage import commons_image_complete_constraint
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_api_kit.exception.validation.FieldValidationErrorCode import FieldValidationErrorCode
from the_music_tree_api_kit.field.AppCharField import AppCharField
from the_music_tree_api_kit.field.foreign_key.PrivateManyToManyField import PrivateManyToManyField
from the_music_tree_api_kit.field.foreign_key.PrivateOneToOneField import PrivateOneToOneField
from the_music_tree_genre_kit.criteria.children.genre.AbstractGenreCriteria import AbstractGenreCriteria
from the_music_tree_genre_kit.criteria.CriteriaSide import CriteriaSide
from the_music_tree_genre_kit.criteria.Fields import Fields
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks

from grow.model.track.Fields import Fields as TrackFields

from ...Criteria import Criteria
from .GenreManager import REQUIRED_ROOT_GENRE_NAMES, GenreManager


class Genre(AbstractGenreCriteria, Criteria):  # type: ignore[django-manager-missing]
    criteria_ptr = PrivateOneToOneField(Criteria, on_delete=models.CASCADE, parent_link=True, related_name="genre")
    essential_songs = PrivateManyToManyField(
        settings.TRACK_MODEL,
        blank=True,
        related_name=TrackFields.ESSENTIAL_FOR_GENRES_RELATED_NAME,
        through="grow.GenreEssentialSong",
    )
    """Curated per-genre, not inherited from or propagated to subgenres."""
    # Wider than the kit's: a `LOCAL:` graph identity can be as long as `Criteria.genre_graph_id`.
    wikidata_id = AppCharField(max_length=255, null=True, blank=True, db_column=Fields.WIKIDATA_ID)

    objects: GenreManager = GenreManager()

    class Meta:
        db_table = "grow_genre"
        constraints = [commons_image_complete_constraint("grow_genre_image_complete")]

    def save(self, *args, **kwargs):
        self.type = CriteriaType.objects.get(pk=CriteriaTypePks.GENRE)
        super().save(*args, **kwargs)

    def _validate_side(self) -> None:
        """Both checks read the published graph, not the row's `parent` and `root`, which a genre does not use."""
        if self.side != CriteriaSide.POP:
            return
        root = self._published_pop_root()
        from grow.genre_graph.parents import classification_links

        others = list(type(self).objects.filter(side=CriteriaSide.POP).exclude(pk=self.pk).values_list("pk", flat=True))
        roots = classification_links(others).roots if others else {}
        if any(found["uuid"] == root["uuid"] for found in roots.values()):
            raise self.second_pop_child_exception()

    def _validate_side_placement(self) -> None:
        if self.side == CriteriaSide.POP:
            self._published_pop_root()

    def _published_pop_root(self) -> dict:
        """The published root of a pop-side genre, which must be its direct parent."""
        from grow.genre_graph.models import GenreClassificationParent
        from grow.genre_graph.parents import classification_links

        root = classification_links([self.pk]).roots.get(self.pk)
        if (
            root is None
            or not GenreClassificationParent.objects.filter(child_id=self.pk, parent_id=root["uuid"]).exists()
        ):
            raise AppValidationException(
                field_name=Fields.SIDE,
                message='side="pop" is only valid on a direct child of a root criteria',
                field_validation_error_code=FieldValidationErrorCode.REFERENCE_INVALID,
            )
        if root["name"] in REQUIRED_ROOT_GENRE_NAMES:
            raise AppValidationException(
                field_name=Fields.SIDE,
                message="side is not applicable under the Mainstream Pop root",
                field_validation_error_code=FieldValidationErrorCode.REFERENCE_INVALID,
            )
        return root
