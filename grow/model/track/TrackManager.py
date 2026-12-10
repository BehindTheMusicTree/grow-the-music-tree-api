from typing import TYPE_CHECKING, Any, TypeVar

from django.db import transaction
from django.db.models import F
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks
from the_music_tree_genre_kit.track.AbstractTrackManager import AbstractTrackManager

from grow.genre_music.source_gate import lock_catalogue_sources
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from grow.query_expressions import InSubquery

if TYPE_CHECKING:
    from the_music_tree_genre_kit.track.Track import Track

T = TypeVar("T", bound="Track")


def _refuse_genre_kwarg(kwargs: dict[str, Any]) -> None:
    if "genre" in kwargs:
        raise TypeError("A song's genre is written through set_song_genre")


class TrackManager(AbstractTrackManager[T]):
    def _is_playable(self, instance: T) -> bool:
        # Mirrored by PLAYABLE in grow/model/song/playable.py, grow/track/bulk_import/merge.py and migration 0051:
        # keep the four in sync.
        return instance.youtube_video_id is not None and instance.youtube_unplayable_reason is None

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

    def _genre_playlists(self, instance: T, genre) -> dict[Any, Any]:
        if genre is None:
            # The owner's Genreless playlist, created on demand: the kit's lookup raises for an owner that was never bootstrapped.
            playlist, _ = self.criteria_playlist_model.objects.get_or_create(
                user=instance.user, criteria=None, type_id=CriteriaTypePks.GENRE.value
            )
            return {playlist.pk: playlist}
        from grow.genre_graph.closure import genre_and_ancestors_query

        query = genre_and_ancestors_query(genre.pk, using=self.db)
        playlists = self.criteria_playlist_model.objects.filter(InSubquery(F("criteria_id"), query))
        return {playlist.pk: playlist for playlist in playlists}

    def sync_genre_playlists(self, instance: T) -> None:
        # The kit reads the legacy `Track.genre` column, which grow no longer writes: the effective genre comes from song_genre.
        from grow.genre_graph.service import song_genre

        if not self._is_playable(instance):
            self._sync_genre_playlists(instance, {})
            return
        self._sync_genre_playlists(instance, self._genre_playlists(instance, song_genre(instance)))

    def _add_to_genre_playlists(self, instance: T) -> None:
        self.sync_genre_playlists(instance)

    def _remove_from_playlists(self, instance: T, playlists: dict[Any, Any], old_genre) -> None:
        # The kit calls this when a track stops being playable.
        self.sync_genre_playlists(instance)

    def _sync_genre_playlists(self, instance: T, desired: dict[Any, Any]) -> None:
        # Diff against the rows that exist: a graph publication changes ancestors without rewriting memberships.
        present = {
            rel.playlist_id: rel.playlist
            for rel in TrackPlaylistRel.objects.filter(
                user=instance.user, track=instance, playlist__criteria_playlist__type_id=CriteriaTypePks.GENRE
            ).select_related("playlist")
        }
        self._insert_genre_rels(instance, [desired[playlist_pk] for playlist_pk in desired.keys() - present.keys()])
        removed = present.keys() - desired.keys()
        if removed:
            TrackPlaylistRel.objects.filter(user=instance.user, track=instance, playlist_id__in=removed).delete()

    def _insert_genre_rels(self, instance: T, playlists: list[Any]) -> None:
        # Genre memberships carry no position. The kit's ORM insert shifts every row of the playlist in `_perform_save`,
        # so these go through bulk_create, which skips `save()`.
        if playlists:
            TrackPlaylistRel.objects.bulk_create(
                [TrackPlaylistRel(user=instance.user, playlist=playlist, track=instance) for playlist in playlists]
            )

    def _add_to_genre_playlists(self, instance: T) -> None:
        self._insert_genre_rels(instance, list(self._genre_playlists(instance, instance.genre).values()))

    def _decrease_position_of_next_tracks_in_old_track_playlists(
        self, user: Any, playlists_with_old_position: list
    ) -> None:
        # Genre memberships hold no position, and `position > NULL` is not a valid lookup: only positioned rows shift.
        super()._decrease_position_of_next_tracks_in_old_track_playlists(
            user, [(playlist, position) for playlist, position in playlists_with_old_position if position is not None]
        )

    def record_semantic_genre_change(self, instance: T, *, old_genre, actor: Any = None) -> None:
        """Side effects of a genre change made through attributions, where no column changed."""
        self._on_track_genre_changed(instance, old_genre=old_genre, actor=actor)
        self.sync_genre_playlists(instance)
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
