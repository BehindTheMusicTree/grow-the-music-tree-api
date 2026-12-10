from typing import Any

from django.db.models import QuerySet
from the_music_tree_genre_kit.criteria.playlist.AbstractCriteriaPlaylistManager import AbstractCriteriaPlaylistManager
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks


class CriteriaPlaylistManager(AbstractCriteriaPlaylistManager):
    def ensure_criterialess(self, user: Any) -> None:
        """
        Creates the user's Genreless and Tagless playlists when missing. A freshly emptied catalogue has none, and
        the song import files genreless songs in the Genreless one. Idempotent.
        """
        for type_pk in (CriteriaTypePks.GENRE, CriteriaTypePks.TAG):
            self.get_or_create(user=user, criteria=None, type_id=type_pk.value)

    def _bulk_prepend_track_rels(self, *, user: Any, playlist: Any, tracks: list[Any]) -> None:
        """Genre playlists hold no play order (#694): add the missing rels unpositioned, touching no other row."""
        if playlist.type_id != CriteriaTypePks.GENRE.value:
            super()._bulk_prepend_track_rels(user=user, playlist=playlist, tracks=tracks)
            return
        rel_model = self.track_playlist_rel_model
        present_ids = set(rel_model.objects.filter(playlist=playlist).values_list("track_id", flat=True))
        rel_model.objects.bulk_create(
            [rel_model(user=user, playlist=playlist, track=track) for track in tracks if track.pk not in present_ids]
        )

    def _move_track_rels_to_playlist_beginning(self, *, source_rels: QuerySet, target_playlist: Any) -> None:
        if target_playlist.type_id != CriteriaTypePks.GENRE.value:
            super()._move_track_rels_to_playlist_beginning(source_rels=source_rels, target_playlist=target_playlist)
            return
        source_rels.update(playlist=target_playlist, position=None)
