from importlib import import_module
from unittest.mock import patch

from django.db import connection
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel

from grow.model.playlist.children.manual.ManualPlaylist import ManualPlaylist
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents

migration_module = import_module("grow.migrations.0198_null_genre_playlist_positions")


def _positions(playlist) -> dict:
    return dict(TrackPlaylistRel.objects.filter(playlist=playlist).values_list("track_id", "position"))


def _set_legacy_positions(playlist, tracks) -> None:
    for position, track in enumerate(tracks, start=1):
        TrackPlaylistRel.objects.filter(playlist=playlist, track=track).update(position=position)


class TestCase(AppTestCase):
    def test_forward_clears_genre_positions_and_keeps_manual_ones(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        first = self.model_fixture_factory.create_song(title="First", genre=rock)
        second = self.model_fixture_factory.create_song(title="Second", genre=rock)
        install_graph_from_parents()
        mix = ManualPlaylist.objects.create(user=None, name="Mix")
        for track in (first, second):
            TrackPlaylistRel.objects.create(user=None, playlist=mix, track=track)
        _set_legacy_positions(rock.criteria_playlist, (second, first))
        _set_legacy_positions(mix, (second, first))
        manual_positions = _positions(mix)

        with connection.schema_editor(atomic=False) as editor:
            migration_module.clear_genre_positions(None, editor)

        assert _positions(rock.criteria_playlist) == {first.pk: None, second.pk: None}
        assert _positions(mix) == manual_positions
        assert set(manual_positions.values()) == {1, 2}

    def test_forward_clears_across_batch_boundaries(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        tracks = [self.model_fixture_factory.create_song(title=f"Song {n}", genre=rock) for n in range(5)]
        install_graph_from_parents()
        _set_legacy_positions(rock.criteria_playlist, reversed(tracks))

        with patch.object(migration_module, "BATCH", 2), connection.schema_editor(atomic=False) as editor:
            migration_module.clear_genre_positions(None, editor)

        assert _positions(rock.criteria_playlist) == {track.pk: None for track in tracks}

    def test_reverse_renumbers_genre_positions_by_track_id(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        first = self.model_fixture_factory.create_song(title="First", genre=rock)
        second = self.model_fixture_factory.create_song(title="Second", genre=rock)
        install_graph_from_parents()

        with connection.cursor() as cursor:
            cursor.execute(migration_module.RENUMBER_BY_TRACK)

        by_track_id = sorted((first, second), key=lambda track: track.pk)
        assert _positions(rock.criteria_playlist) == {track.pk: n for n, track in enumerate(by_track_id, start=1)}
