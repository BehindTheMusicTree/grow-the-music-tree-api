from typing import TYPE_CHECKING, cast

from django.conf import settings
from django.db import models
from django.db.models import F, Func
from django.db.models.functions import Lower
from the_music_tree_genre_kit.criteria.AbstractCriteria import AbstractCriteria
from the_music_tree_genre_kit.track_mixin.TrackMixin import TrackMixin

from .CriteriaManager import CriteriaManager
from .Fields import Fields

if TYPE_CHECKING:
    from the_music_tree_genre_kit.track.Track import Track

    from grow.model.playlist.children.criteria.CriteriaPlaylist import CriteriaPlaylist


class Criteria(AbstractCriteria, TrackMixin):
    genre_graph_id = models.CharField(max_length=255, null=True, blank=True, unique=True, db_column="semantic_identity")
    # Stable genre key, frozen when the graph identity changes; see grow/genre_graph/tmt_ids.py.
    tmt_id = models.CharField(max_length=16, null=True, unique=True)
    graph_node = models.OneToOneField(
        "the_music_tree_genre_kit.GenreGraphNode",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="grow_criteria",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="%(class)ss", null=True, blank=True
    )
    # Search key, trigram-indexed by migration 0106; see GenreManager.search.
    folded_name = models.GeneratedField(
        expression=Func(F(Fields.NAME_INTERNAL), function="grow_search_norm"),
        output_field=models.TextField(),
        db_persist=True,
    )

    if TYPE_CHECKING:
        criteria_playlist: CriteriaPlaylist

    objects: CriteriaManager = CriteriaManager()

    @property
    def tracks(self) -> models.QuerySet[Track]:
        # The songs attributed to this criteria through membership (`grow_song.genre_id`), the only genre authority
        # since migration 0034. Imported lazily to avoid a load-time cycle with the song models. Keyed by pk: the
        # membership targets `Genre`, so a tag (no genre row) matches none.
        from grow.model.song.Song import Song

        return cast("models.QuerySet[Track]", Song.objects.filter(membership_genre_id=self.pk))

    class Meta:
        db_table = "grow_criteria"
        verbose_name = "Criteria"
        verbose_name_plural = "Criterias"
        constraints = [
            models.CheckConstraint(condition=~models.Q(_name=""), name="%(class)s_non_empty_name"),
            models.UniqueConstraint(
                Lower(Fields.NAME_INTERNAL),
                condition=models.Q(user__isnull=True, graph_node__isnull=True, genre_graph_id__isnull=True),
                name="unique_canonical_name",
            ),
            models.CheckConstraint(
                condition=models.Q(graph_node__isnull=True) | models.Q(user__isnull=True, type_id=0),
                name="graph_criteria_reference_genre",
            ),
            models.UniqueConstraint(
                Lower(Fields.NAME_INTERNAL),
                Fields.USER,
                condition=models.Q(user__isnull=False),
                name="unique_name_per_user",
            ),
        ]
        indexes = [
            models.Index(fields=[Fields.USER, Fields.NAME_INTERNAL], name="%(class)s_user_name_idx"),
            models.Index(fields=[Fields.USER, Fields.UUID], name="%(class)s_user_uuid_idx"),
        ]
