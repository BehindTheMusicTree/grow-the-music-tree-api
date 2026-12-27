import pytest
from django.contrib.auth import get_user_model

from tests.fixture_app.models import Album, Artist, Criteria, Track
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks


@pytest.fixture
def user():
    return get_user_model().objects.create(username="fixture-user")


@pytest.fixture
def genre_type():
    return CriteriaType.objects.create(pk=int(CriteriaTypePks.GENRE), label="genre")


@pytest.fixture
def tag_type():
    return CriteriaType.objects.create(pk=int(CriteriaTypePks.TAG), label="tag")


@pytest.fixture
def genre_tree(user, genre_type, tag_type):
    root = Criteria(user=user, type=genre_type)
    root._name = "Electronic"
    root.save()

    child = Criteria(user=user, type=genre_type, parent=root)
    child._name = "House"
    child.save()

    return root, child


@pytest.mark.django_db
def test_create_track_with_artists_sets_them(user, genre_tree):
    artist = Artist.objects.create(user=user, name="Daft Punk")

    track = Track.objects.create(user=user, artists=[artist])

    assert list(track.artists.all()) == [artist]


@pytest.mark.django_db
def test_update_instance_swapping_album_deletes_orphaned_old_album_and_artists(user, genre_tree):
    old_artist = Artist.objects.create(user=user, name="Solo Artist")
    old_album = Album.objects.create(user=user, name="Solo Album")
    old_album.album_artists.set([old_artist])
    new_album = Album.objects.create(user=user, name="New Album")

    track = Track.objects.create(user=user, album=old_album, artists=[old_artist])

    Track.objects.update_instance(track, album=new_album, artists=[])

    assert not Album.objects.filter(pk=old_album.pk).exists()
    assert not Artist.objects.filter(pk=old_artist.pk).exists()
    assert Album.objects.filter(pk=new_album.pk).exists()


@pytest.mark.django_db
def test_update_instance_calls_on_updated_hook(user, genre_tree, monkeypatch):
    _root, child = genre_tree
    track = Track.objects.create(user=user, genre=child)
    calls = []
    monkeypatch.setattr(Track.objects, "_on_updated", lambda old, new: calls.append((old, new)))

    updated = Track.objects.update_instance(track, title="Renamed")

    assert calls == [(track, updated)]


@pytest.mark.django_db
def test_delete_instance_with_checking_album_and_artists_removes_orphaned_album_and_artists(user, genre_tree):
    artist = Artist.objects.create(user=user, name="Solo Artist")
    album = Album.objects.create(user=user, name="Solo Album")
    album.album_artists.set([artist])
    track = Track.objects.create(user=user, album=album, artists=[artist])

    Track.objects.delete_instance_with_checking_album_and_artists_potential_deletion(track)

    assert not Track.objects.filter(pk=track.pk).exists()
    assert not Album.objects.filter(pk=album.pk).exists()
    assert not Artist.objects.filter(pk=artist.pk).exists()


@pytest.mark.django_db
def test_delete_instance_with_checking_album_and_artists_keeps_album_linked_to_other_tracks(user, genre_tree):
    album = Album.objects.create(user=user, name="Shared Album")
    track_a = Track.objects.create(user=user, album=album)
    Track.objects.create(user=user, album=album)

    Track.objects.delete_instance_with_checking_album_and_artists_potential_deletion(track_a)

    assert Album.objects.filter(pk=album.pk).exists()


@pytest.mark.django_db
def test_delete_instance_removes_the_track_and_its_orphaned_album_and_artists(user, genre_tree):
    _root, child = genre_tree
    artist = Artist.objects.create(user=user, name="Solo Artist")
    album = Album.objects.create(user=user, name="Solo Album")
    album.album_artists.set([artist])
    track = Track.objects.create(user=user, genre=child, album=album, artists=[artist])
    track_pk = track.pk

    Track.objects.delete_instance(track)

    assert not Track.objects.filter(pk=track_pk).exists()
    assert not Album.objects.filter(pk=album.pk).exists()
    assert not Artist.objects.filter(pk=artist.pk).exists()


@pytest.mark.django_db
def test_update_instance_genre_change_calls_on_track_genre_changed(user, genre_tree, monkeypatch):
    root, child = genre_tree
    track = Track.objects.create(user=user, genre=child)
    genre_changes = []
    monkeypatch.setattr(
        Track.objects, "_on_track_genre_changed", lambda instance, old_genre, actor: genre_changes.append(old_genre)
    )

    Track.objects.update_instance(track, genre=root)

    assert genre_changes == [child]
