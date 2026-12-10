from unittest.mock import patch
from uuid import uuid4

from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel

from grow.genre_graph.service import set_song_genre
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from grow.model.song.Song import Song
from grow.model.song.SongCurationManager import SongCurationManager
from tests.utils.AppTestCase import AppTestCase
from tests.utils.song_graph import install_graph_from_parents

PROVENANCE = {"decisionId": "test-song-genre", "source": "test", "rationale": "Synthetic test decision."}
FETCH = "grow.model.song.SongCurationManager.fetch_video_metadata"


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

    def _playlist_ids(self, track: Song) -> set:
        return set(TrackPlaylistRel.objects.filter(track=track).values_list("playlist_id", flat=True))

    def test_only_playable_song_joins_genre_playlists(self):
        rock = self.model_fixture_factory.create_genre(name="Rock")
        playable = self.model_fixture_factory.create_song(title="Playable", genre=rock)
        no_video = self.model_fixture_factory.create_song(title="No video", genre=rock, youtube_video_id=None)
        blocked = self.model_fixture_factory.create_song(
            title="Blocked", genre=rock, youtube_unplayable_reason="not_embeddable"
        )

        install_graph_from_parents()
        # Created before the graph existed, so they joined the genreless playlist: resync them as a genre change does.
        for song in (playable, no_video, blocked):
            Song.objects.record_semantic_genre_change(song, old_genre=None)
        assert self._playlist_ids(playable) == {rock.criteria_playlist.pk}
        assert self._playlist_ids(no_video) == self._playlist_ids(blocked) == set()

    def test_update_instance_linking_a_video_joins_genre_playlists(self):
        rock = self.model_fixture_factory.create_genre(name="Rock")
        prog = self.model_fixture_factory.create_genre(name="Progressive Rock", parent=rock)
        track = self.model_fixture_factory.create_song(title="wech", genre=prog, youtube_video_id=None)
        install_graph_from_parents()

        Song.objects.update_instance(track, youtube_video_id="abc123defgh")

        assert self._playlist_ids(track) == {rock.criteria_playlist.pk, prog.criteria_playlist.pk}

    def test_create_into_genre_leaves_existing_members_untouched(self):
        rock = self.model_fixture_factory.create_genre(name="Rock")
        older = self.model_fixture_factory.create_song(title="Older", genre=rock)
        install_graph_from_parents()
        older_rel = TrackPlaylistRel.objects.filter(track=older, playlist=rock.criteria_playlist)
        row = older_rel.extra(select={"xmin": "xmin::text::bigint"}).values("position", "xmin").get()

        newer = self.model_fixture_factory.create_song(title="Newer", genre=rock)
        self._move_song(newer, None, rock)

        assert older_rel.extra(select={"xmin": "xmin::text::bigint"}).values("position", "xmin").get() == row

    def test_update_instance_becoming_unplayable_leaves_other_genre_members_unpositioned(self):
        rock = self.model_fixture_factory.create_genre(name="Rock")
        older = self.model_fixture_factory.create_song(title="Older", genre=rock)
        track = self.model_fixture_factory.create_song(title="wech", genre=rock)
        install_graph_from_parents()

        Song.objects.update_instance(track, youtube_unplayable_reason="not_embeddable")

        assert self._playlist_ids(track) == set()
        assert list(TrackPlaylistRel.objects.filter(track=older).values_list("position", flat=True)) == [None]

    def test_playability_joins_the_graph_genre_and_ancestors_not_the_legacy_column(self):
        rock = self.model_fixture_factory.create_genre(name="Rock")
        prog = self.model_fixture_factory.create_genre(name="Progressive Rock", parent=rock)
        pop = self.model_fixture_factory.create_genre(name="Pop")
        track = self.model_fixture_factory.create_song(
            title="wech", genre=prog, youtube_video_id=None, musicbrainz_recording_id=uuid4()
        )
        install_graph_from_parents()
        # Legacy column left stale on purpose: grow must not read it.
        Song.objects.filter(pk=track.pk).update(genre=pop)

        with patch(FETCH, return_value=(None, {"mode": "allowed", "countries": ["FR"]})):
            SongCurationManager().update_youtube(track, {"youtube_video_id": "abc123defgh"}, actor=self.admin)

        assert self._playlist_ids(track) == {rock.criteria_playlist.pk, prog.criteria_playlist.pk}

    def test_genre_kwarg_is_refused_on_create_and_update(self):
        rock = self.model_fixture_factory.create_genre(name="Rock")
        track = self.model_fixture_factory.create_song(title="wech", genre=rock)

        with self.assertRaises(TypeError):
            Song.objects.create(title="Refused", genre=rock)
        with self.assertRaises(TypeError):
            Song.objects.update_instance(track, genre=rock)
