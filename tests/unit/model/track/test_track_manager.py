from grow.genre_graph.service import set_song_genre
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from grow.model.song.Song import Song
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents

PROVENANCE = {"decisionId": "test-song-genre", "source": "test", "rationale": "Synthetic test decision."}


class TestCase(AppTestCase):
    def _move_song(self, song, old, new, actor=None):
        # install_graph_from_parents() wrote the target's graph_node after this instance was loaded.
        new.refresh_from_db()
        set_song_genre(song, new, provenance=PROVENANCE)
        Song.objects.record_semantic_genre_change(song, old_genre=old, actor=actor)

    def test_genre_change_without_actor_does_not_lock_and_logs_pipeline_history(self):
        rock = self.model_fixture_factory.create_genre(name="Rock")
        pop = self.model_fixture_factory.create_genre(name="Pop")
        track = self.model_fixture_factory.create_song(title="wech", genre=rock)
        install_graph_from_parents()

        self._move_song(track, rock, pop)

        track.refresh_from_db()
        assert track.is_manually_edited is False
        entry = HistoryEntry.objects.get(content_uuid=track.uuid, action=HistoryAction.GENRE_CHANGED)
        assert entry.actor is None
        assert entry.old_value == "Rock"
        assert entry.new_value == "Pop"
        assert entry.uuid.version == 7

    def test_genre_change_with_actor_locks_and_logs_admin_history(self):
        rock = self.model_fixture_factory.create_genre(name="Rock")
        pop = self.model_fixture_factory.create_genre(name="Pop")
        track = self.model_fixture_factory.create_song(title="wech", genre=rock)
        install_graph_from_parents()

        self._move_song(track, rock, pop, actor=self.admin)

        track.refresh_from_db()
        assert track.is_manually_edited is True
        entry = HistoryEntry.objects.get(content_uuid=track.uuid, action=HistoryAction.GENRE_CHANGED)
        assert entry.actor == self.admin

    def test_genre_kwarg_is_refused_on_create_and_update(self):
        rock = self.model_fixture_factory.create_genre(name="Rock")
        track = self.model_fixture_factory.create_song(title="wech", genre=rock)

        with self.assertRaises(TypeError):
            Song.objects.create(title="Refused", genre=rock)
        with self.assertRaises(TypeError):
            Song.objects.update_instance(track, genre=rock)
