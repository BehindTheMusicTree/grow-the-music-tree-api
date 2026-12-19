import pytest
from django.db import connection

from grow.model.criteria.children.genre.Genre import Genre
from grow.model.song.Song import Song
from tests.utils.ModelFixtureFactory import ModelFixtureFactory


@pytest.mark.django_db
def test_delete_genre_without_songs_removes_it_and_keeps_other_songs():
    factory = ModelFixtureFactory(None)
    parent = factory.create_genre("Parent")
    child = factory.create_genre("Child", parent=parent)
    other = factory.create_song("Other", None)

    Genre.objects.delete_instance(child)

    assert not Genre.objects.filter(pk=child.pk).exists()
    assert Genre.objects.filter(pk=parent.pk).exists()
    assert Song.objects.filter(pk=other.pk).exists()


@pytest.mark.django_db
def test_song_still_attributed_to_a_deleted_genre_rolls_the_whole_delete_back():
    # Inconsistent state: a membership with no graph node behind it. Only the maintenance switch may write it.
    factory = ModelFixtureFactory(None)
    doomed = factory.create_genre("Doomed")
    survivor = factory.create_genre("Survivor")
    song = factory.create_song("Song", None)
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('grow.membership_maintenance', 'on', true)")
    Song.objects.filter(pk=song.pk).update(membership_genre=doomed)

    with pytest.raises(RuntimeError, match="still attributed"):
        Genre.objects.delete_instance(doomed)

    assert Genre.objects.filter(pk=doomed.pk).exists()
    assert Genre.objects.filter(pk=survivor.pk).exists()
    assert Song.objects.get(pk=song.pk).membership_genre_id == doomed.pk
