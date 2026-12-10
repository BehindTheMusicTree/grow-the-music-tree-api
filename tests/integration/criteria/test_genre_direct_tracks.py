import pytest

from grow.model.criteria.children.genre.Genre import Genre
from grow.model.song.Song import Song
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_song_graph

pytestmark = pytest.mark.django_db


def test_direct_tracks_follow_the_grow_membership_not_the_legacy_column():
    factory = ModelFixtureFactory(None)
    rock = factory.create_genre("Rock")
    jazz = factory.create_genre("Jazz")
    song = factory.create_song("Song", rock)
    # The legacy column points at Jazz; the attribution to Rock is the only authority.
    Song.objects.filter(pk=song.pk).update(genre=jazz)
    install_song_graph({rock: [song], jazz: []})

    assert list(Genre.objects._get_direct_tracks(rock)) == [song]
    assert not Genre.objects._get_direct_tracks(jazz).exists()
