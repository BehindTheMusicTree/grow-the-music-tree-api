from typing import TYPE_CHECKING, Any, TypeVar

from django.apps import apps
from django.conf import settings
from django.db import transaction
from the_music_tree_api_kit.public_standard_resource.StandardResourceManager import StandardResourceManager

from .Fields import Fields

if TYPE_CHECKING:
    from .Track import Track

T = TypeVar("T", bound="Track")


class AbstractTrackManager(StandardResourceManager[T]):
    """
    `genre_field` names the track's ForeignKey to `settings.CRITERIA_MODEL` that holds its genre, and the app owns its
    semantics (a consumer may derive it elsewhere).
    """

    model: type[T]
    genre_field: str

    def _genre_of(self, instance: T) -> Any:
        return getattr(instance, self.genre_field)

    def _model_has_field(self, name: str) -> bool:
        return any(field.name == name for field in self.model._meta.get_fields())

    def _model_has_manual_edit_field(self) -> bool:
        """
        Whether this manager's model declares the `is_manually_edited` column. Only a
        concrete video-linkable `Track` subtype (e.g. `YoutubeTrack`) does.
        """
        return self._model_has_field("is_manually_edited")

    def _on_track_genre_changed(self, instance: T, *, old_genre, actor: Any = None) -> None:
        """
        Hook: called whenever the genre field changes via `update_instance` -- distinct from
        `AbstractCriteriaManager._on_tracks_genre_moved`, which only fires when the
        track's genre criteria itself gets deleted. No-op by default; a concrete app
        overrides it to log history.
        """

    def create(self, actor: Any = None, **kwargs) -> T:
        with transaction.atomic():
            artists = kwargs.pop(Fields.ARTISTS, None)

            instance: T = super().create(**kwargs)
            if artists:
                instance.artists.set(artists)

        return instance

    def update_instance(self, old_instance: T, actor: Any = None, **kwargs) -> T:
        album_model = apps.get_model(settings.ALBUM_MODEL)
        artist_model = apps.get_model(settings.ARTIST_MODEL)

        with transaction.atomic():
            old_album_artists_list = []
            if old_instance.album:
                # list() makes a copy of the QuerySet before the deletion
                old_album_artists_list = list(old_instance.album.album_artists.all())
                old_album = old_instance.album
            else:
                old_album = None

            old_genre = self._genre_of(old_instance)
            # list() makes a copy of the QuerySet before the deletion
            old_artists_list = list(old_instance.artists.all())

            updated_instance: T = super().update_instance(old_instance, **kwargs)

            if old_genre != self._genre_of(updated_instance):
                self._on_track_genre_changed(updated_instance, old_genre=old_genre, actor=actor)

            if old_album and updated_instance.album and old_album != updated_instance.album:
                album_model.objects.delete_instance_if_no_track_linked_with_potential_album_artist_deletion(old_album)
                for album_artist in old_album_artists_list:
                    artist_model.objects.delete_instance_if_nothing_linked(album_artist)

            if len(old_artists_list) > 0:
                current_track_artists_list = list(updated_instance.artists.all())
                for old_track_artist in old_artists_list:
                    if old_track_artist not in current_track_artists_list:
                        artist_model.objects.delete_instance_if_nothing_linked(old_track_artist)

            self._on_updated(old_instance, updated_instance)

            return updated_instance

    def _on_updated(self, old_instance: T, updated_instance: T) -> None:
        """Hook for consumers to react to a track update, inside its transaction."""

    def delete_instance(self, instance: T, actor: Any = None):
        with transaction.atomic():
            self.delete_instance_with_checking_album_and_artists_potential_deletion(instance)

    def delete_instance_with_checking_album_and_artists_potential_deletion(self, instance: T):
        album_model = apps.get_model(settings.ALBUM_MODEL)
        artist_model = apps.get_model(settings.ARTIST_MODEL)

        artists = list(instance.artists.all())  # list() makes a copy of the QuerySet before the deletion
        album = instance.album

        # The order of the deletions is important for deletion rollback testing. Be carefull before changing it.
        instance.delete()

        if album:
            album_model.objects.delete_instance_if_no_track_linked_with_potential_album_artist_deletion(album)
        for artist in artists:
            artist_model.objects.delete_instance_if_nothing_linked(artist)
