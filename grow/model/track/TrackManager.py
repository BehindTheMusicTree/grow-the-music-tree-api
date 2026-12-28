from typing import TYPE_CHECKING, Any, TypeVar

from django.db import transaction
from the_music_tree_genre_kit.track.AbstractTrackManager import AbstractTrackManager

from grow.genre_music.source_gate import lock_catalogue_sources
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry

if TYPE_CHECKING:
    from the_music_tree_genre_kit.track.Track import Track

T = TypeVar("T", bound="Track")


_GENRE_KWARGS = frozenset({"genre", "genre_id", "membership_genre", "membership_genre_id"})


def _refuse_genre_kwarg(kwargs: dict[str, Any]) -> None:
    if _GENRE_KWARGS.intersection(kwargs):
        raise TypeError("A song's genre is written through set_song_genre")


class TrackManager(AbstractTrackManager[T]):
    genre_field = "membership_genre"

    def create(self, actor: Any = None, **kwargs) -> T:
        _refuse_genre_kwarg(kwargs)
        with transaction.atomic():
            lock_catalogue_sources(using=self.db)
            instance = super().create(actor=actor, **kwargs)
            self._refresh_search(instance)
            self._refresh_artist_songs(instance)
        return instance

    @transaction.atomic
    def update_instance(self, old_instance: T, actor: Any = None, **kwargs) -> T:
        _refuse_genre_kwarg(kwargs)
        # Serialize before reloading, so membership updates use committed state.
        lock_catalogue_sources(using=self.db)
        old_instance.refresh_from_db(using=self.db)
        return super().update_instance(old_instance, actor=actor, **kwargs)

    @transaction.atomic
    def delete_instance(self, instance: T, actor: Any = None):
        lock_catalogue_sources(using=self.db)
        instance.refresh_from_db(using=self.db)
        return super().delete_instance(instance, actor=actor)

    def record_semantic_genre_change(self, instance: T, *, old_genre, actor: Any = None) -> None:
        """Side effects of a genre change made through attributions, where no column changed."""
        self._on_track_genre_changed(instance, old_genre=old_genre, actor=actor)
        self._refresh_search(instance)

    def _on_updated(self, old_instance: T, updated_instance: T) -> None:
        self._refresh_search(updated_instance)
        self._refresh_artist_songs(updated_instance)

    @staticmethod
    def _refresh_artist_songs(instance: T) -> None:
        # Deletions need no hook: the rows cascade with their song or artist.
        from grow.model.artist_song.ArtistSong import ArtistSong

        ArtistSong.objects.refresh_songs([instance.pk])

    @staticmethod
    def _refresh_search(instance: T) -> None:
        from grow.model.song_search.SongSearch import SongSearch

        SongSearch.objects.refresh([instance.pk])

    def _on_track_genre_changed(self, instance: T, *, old_genre, actor: Any = None) -> None:
        if actor is not None and self._model_has_manual_edit_field():
            instance.is_manually_edited = True
            instance.save(update_fields=["is_manually_edited"])
        from grow.genre_graph.service import song_genre

        new_genre = song_genre(instance)
        HistoryEntry.objects.record(
            instance,
            action=HistoryAction.GENRE_CHANGED,
            actor=actor,
            old_value=old_genre.name if old_genre else None,
            new_value=new_genre.name if new_genre else None,
        )
