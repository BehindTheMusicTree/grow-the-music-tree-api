from datetime import datetime

from django.contrib.auth.models import User
from django.utils import timezone

from grow.model.album.Album import Album
from grow.model.artist.Artist import Artist
from grow.model.artist_link.ArtistLink import ArtistLink
from grow.model.artist_membership.ArtistMembership import ArtistMembership
from grow.model.artist_place.ArtistPlace import ArtistPlace
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.children.tag.Tag import Tag
from grow.model.criteria.Criteria import Criteria
from grow.model.criteria.Fields import Fields as CriteriaFields
from grow.model.song.Song import Song
from tests.utils.song_graph import declare_parents, record_song_genre


class ModelFixtureFactory:
    default_user: User | None

    def __init__(self, default_user: User | None) -> None:
        self.default_user = default_user

    def _create_criteria(self, name: str, model_class: type[Criteria], **kwargs) -> Criteria:
        now = timezone.make_aware(datetime.now())
        model_fields = {
            CriteriaFields.CREATED_ON: kwargs.get(CriteriaFields.CREATED_ON, now),
            CriteriaFields.UPDATED_ON: kwargs.get(CriteriaFields.UPDATED_ON, now),
            CriteriaFields.NAME_PUBLIC: name,
        }
        if model_class is not Genre:
            model_fields[CriteriaFields.PARENT] = None
        model_fields.update(kwargs)
        return model_class.objects.create(**model_fields)

    def create_genre(self, name: str, parent: Genre | None = None, **kwargs) -> Genre:
        """``parent`` reaches the graph at the next ``install_graph_from_parents``; the row has none."""
        genre = self._create_criteria(name=name, model_class=Genre, **kwargs)
        if parent is not None:
            declare_parents(genre, parent)
        return genre

    def create_tag(self, name: str, **kwargs) -> Tag:
        return self._create_criteria(name=name, model_class=Tag, **kwargs)

    def create_artist(self, name: str, **kwargs) -> Artist:
        return Artist.objects.create(name=name, **kwargs)

    def create_artist_membership(self, group: Artist, member: Artist, **kwargs) -> ArtistMembership:
        return ArtistMembership.objects.create(group=group, member=member, **kwargs)

    def create_artist_link(self, artist: Artist, kind: str, url: str) -> ArtistLink:
        return ArtistLink.objects.create(artist=artist, kind=kind, url=url)

    def create_artist_place(self, artist: Artist, source: str, relationship: str, **kwargs) -> ArtistPlace:
        return ArtistPlace.objects.create(artist=artist, source=source, relationship=relationship, **kwargs)

    def create_album(self, name: str, **kwargs) -> Album:
        return Album.objects.create(name=name, **kwargs)

    def create_song(self, title: str, genre: Genre, user: User | None = None, **kwargs) -> Song:
        kwargs.setdefault("youtube_video_id", "dQw4w9WgXcQ")
        song = Song.objects.create(user=user or self.default_user, title=title, **kwargs)
        record_song_genre(song, genre)
        return song
