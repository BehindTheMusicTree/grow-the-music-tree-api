import gzip
import json
import time
import uuid
from unittest.mock import ANY, patch

import pytest
from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.http import UnreadablePostError
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel

from grow.artist_song.rebuild import rebuild_artist_song
from grow.bulk_import.BulkImportDeletion import BulkImportDeletion
from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.bulk_import.ImportAttempt import ImportAttempt
from grow.bulk_import.run_steps import run_steps
from grow.bulk_import.staging_partitions import purge_orphan_staging
from grow.genre_music.catalogue_verification import stored_catalogue_bucket_counts, verify_catalogue_counts
from grow.genre_music.membership import membership_bucket_counts, stored_membership_bucket_counts
from grow.genre_music.views import genre_views_count
from grow.genre_selection_counts import projection as selection_counts
from grow.genre_selection_counts.verification import check as check_selection_counts
from grow.model.artist.Artist import Artist
from grow.model.artist_song.ArtistSong import ArtistSong
from grow.model.artist_song.ArtistSongState import ArtistSongState
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from grow.model.import_run.ImportRun import ImportRun
from grow.model.playlist.children.criteria.CriteriaPlaylist import CriteriaPlaylist
from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from grow.model.song.Song import Song
from grow.model.song_search.SongSearch import SongSearch
from grow.model.song_search.SongSearchState import SongSearchState
from grow.song_search.rebuild import rebuild_song_search
from grow.track.bulk_import.merge import _merge
from grow.track.bulk_import.SongImportStaging import SongImportStaging
from tests.utils.AppTestCase import AppTestCase
from tests.utils.essential_songs import add_essential_song
from tests.utils.song_graph import install_graph_from_parents, install_song_graph, link_extra_parents
from tests.utils.staging import ensure_staging_partitions

MBID = "b1a9c0e9-d987-4042-ae91-78d6a3267d69"
OTHER_MBID = "0c4b2a83-6a5c-4c1d-9f43-3b9d8f0b2e11"
SONG = {
    "musicbrainz_recording_id": MBID,
    "title": "Comfortably Numb",
    "artist": "Pink Floyd",
    "youtube_video_id": "abc123defgh",
    "youtube_unplayable_reason": None,
    "genre_name": "Rock",
    "first_release_year": None,
}
EVIDENCE = {"decisionId": "import-test", "source": "fixture", "rationale": "Reviewed"}
ARTIST_MBID = "83d91898-7763-47d7-b03b-b92132375c47"
RUNS = reverse("song-list") + "songs/import-runs/"


def _gzip_ndjson(songs: list[dict]) -> bytes:
    return gzip.compress("".join(json.dumps(song) + "\n" for song in songs).encode())


class TestImportRunProtocol(AppTestCase):
    def test_run_without_review_metadata_then_400_and_earlier_upload_kept(self):
        run_id = self._create_run()

        for mode in ("full", "delta"):
            response = self.api_client.post(path=RUNS, data={"mode": mode})
            assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert list(BulkImportRun.objects.values_list("pk", flat=True)) == [run_id]

    def _create_run(self, mode: str = "full") -> int:
        genre = Genre.objects.all().first() or self.model_fixture_factory.create_genre("Rock")
        dataset = install_song_graph({genre: []})
        dataset.refresh_from_db()
        response = self.api_client.post(
            path=RUNS,
            data={
                "mode": mode,
                "graph_revision": str(dataset.revision),
                "membership_revision": str(dataset.membership_revision),
                "expected_parts": {"songs": 1, "assignments": 1, **({"deletions": 0} if mode == "delta" else {})},
            },
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED, response.content
        return response.data["run_id"]

    def test_create_run_abandons_earlier_runs(self):
        first = self._create_run()
        ensure_staging_partitions(first)
        SongImportStaging.objects.create(
            run_id=first, part=0, musicbrainz_recording_id=MBID, title="t", artist="a", genre_name=None
        )

        committed = BulkImportRun.objects.create(kind=ImportRun.Kind.SONGS, committed_on=timezone.now())
        ensure_staging_partitions(committed.pk)
        SongImportStaging.objects.create(
            run_id=committed.pk, part=0, musicbrainz_recording_id=MBID, title="t", artist="a", genre_name=None
        )

        second = self._create_run()
        purge_orphan_staging()  # queued by the request for the worker

        assert sorted(BulkImportRun.objects.values_list("pk", flat=True)) == [committed.pk, second]
        assert list(SongImportStaging.objects.values_list("run_id", flat=True)) == [committed.pk]

    def test_create_run_with_unknown_mode_then_400(self):
        assert self.api_client.post(path=RUNS, data={"mode": "partial"}).status_code == status.HTTP_400_BAD_REQUEST

    def test_deletions_on_full_run_then_400(self):
        run_id = self._create_run()

        response = self.api_client.put(
            path=f"{RUNS}{run_id}/deletions/", data=b"", format=None, content_type="application/x-ndjson"
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_invalid_deletion_then_400_and_nothing_staged(self):
        run_id = self._create_run("delta")

        for body in (b"not gzip", _gzip_ndjson([{"musicbrainz_recording_id": "nope"}]), _gzip_ndjson([{"id": MBID}])):
            response = self.api_client.put(
                path=f"{RUNS}{run_id}/deletions/",
                data=body,
                format=None,
                content_type="application/x-ndjson",
                HTTP_CONTENT_ENCODING="gzip",
            )
            assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not BulkImportDeletion.objects.exists()

    def test_part_upload_interrupted_then_400_and_nothing_staged(self):
        run_id = self._create_run()

        with patch("grow.view.viewset.mixin.BulkImportRunMixin.shutil.copyfileobj", side_effect=UnreadablePostError):
            response = self.api_client.put(
                path=f"{RUNS}{run_id}/parts/0/",
                data=_gzip_ndjson([SONG]),
                format=None,
                content_type="application/x-ndjson",
                HTTP_CONTENT_ENCODING="gzip",
            )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert not SongImportStaging.objects.exists()

    def test_deletions_upload_interrupted_then_400(self):
        run_id = self._create_run("delta")

        with patch("grow.view.viewset.mixin.BulkImportRunMixin.shutil.copyfileobj", side_effect=UnreadablePostError):
            response = self.api_client.put(
                path=f"{RUNS}{run_id}/deletions/",
                data=_gzip_ndjson([{"musicbrainz_recording_id": MBID}]),
                format=None,
                content_type="application/x-ndjson",
                HTTP_CONTENT_ENCODING="gzip",
            )

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_commit_unknown_run_then_404(self):
        assert self.api_client.post(path=f"{RUNS}999/commit/").status_code == status.HTTP_404_NOT_FOUND

    def test_part_or_commit_on_committed_run_then_400(self):
        run_id = self._create_run()
        BulkImportRun.objects.filter(pk=run_id).update(committed_on="2026-01-01T00:00:00Z")

        part = self.api_client.put(
            path=f"{RUNS}{run_id}/parts/0/", data=b"", format=None, content_type="application/x-ndjson"
        )
        commit = self.api_client.post(path=f"{RUNS}{run_id}/commit/")

        assert (part.status_code, commit.status_code) == (status.HTTP_400_BAD_REQUEST, status.HTTP_400_BAD_REQUEST)

    def test_status_reports_pending_for_unknown_task(self):
        response = self.api_client.get(path=reverse("song-list") + "songs/import/does-not-exist/status/")

        assert response.data["status"] == "pending"

    def test_list_includes_tracks_without_video_and_unassigned_songs(self):
        genre = self.model_fixture_factory.create_genre("Rock")
        kept = self.model_fixture_factory.create_song(title="Kept", genre=genre, youtube_video_id="abc123defgh")
        no_video = self.model_fixture_factory.create_song(title="No video", genre=genre, youtube_video_id=None)
        self.model_fixture_factory.create_song(title="No genre", genre=None, youtube_video_id="xyz789uvwab")

        install_song_graph({genre: [kept, no_video]})

        response = self.api_client.get(path=reverse("song-list"))

        assert sorted(track["title"] for track in response.json()["results"]) == ["Kept", "No genre", "No video"]


class TestImportRunMerge(AppTestCase):
    def setUp(self):
        super().setUp()
        self.pipeline = APIClient()
        self.pipeline.credentials(HTTP_X_API_KEY=settings.PIPELINE_API_KEY)

    def _upload(self, run_id: int, part: int, body: bytes, client=None):
        return (client or self.api_client).put(
            path=f"{RUNS}{run_id}/parts/{part}/",
            data=body,
            format=None,
            content_type="application/x-ndjson",
            HTTP_CONTENT_ENCODING="gzip",
        )

    def _upload_deletions(self, run_id: int, deleted: tuple[str, ...], client=None):
        body = _gzip_ndjson([{"musicbrainz_recording_id": mbid} for mbid in deleted])
        return (client or self.api_client).put(
            path=f"{RUNS}{run_id}/deletions/",
            data=body,
            format=None,
            content_type="application/x-ndjson",
            HTTP_CONTENT_ENCODING="gzip",
        )

    def _review(self, songs: list[dict]) -> tuple[dict, list[dict]]:
        """Installs a graph mirroring the stored genres and derives the reviewed assignments from `genre_name`."""
        dataset = install_graph_from_parents()
        dataset.refresh_from_db()  # attributions bump the membership revision after the graph is installed
        by_name = {genre.name.lower(): genre for genre in Genre.objects.all()}
        rows = []
        for song in songs:
            name = song.get("genre_name")
            genre = by_name.get(name.lower()) if name else None
            rows.append(
                {
                    "musicbrainz_recording_id": song["musicbrainz_recording_id"],
                    "assignments": {f"LOCAL:{genre.pk}": [EVIDENCE]} if genre else {},
                }
            )
        return {
            "graph_revision": str(dataset.revision),
            "membership_revision": str(dataset.membership_revision),
        }, rows

    def _upload_assignments(self, run_id: int, rows: list[dict], client=None):
        return (client or self.api_client).put(
            path=f"{RUNS}{run_id}/assignments/parts/0/",
            data=_gzip_ndjson(rows),
            format=None,
            content_type="application/x-ndjson",
            HTTP_CONTENT_ENCODING="gzip",
        )

    def _open_run(self, *, parts: int = 1) -> int:
        """Creates a reviewed run with nothing uploaded yet."""
        revisions, _ = self._review([])
        created = self.api_client.post(
            path=RUNS, data={**revisions, "expected_parts": {"songs": parts, "assignments": 1}}, format="json"
        )
        assert created.status_code == status.HTTP_201_CREATED, created.content
        return created.data["run_id"]

    def _create_run(self, *parts: list[dict], client=None, mode: str = "full", deleted: tuple[str, ...] = ()) -> int:
        """Creates a reviewed run and uploads every stream; returns the run id, ready to commit."""
        client = client or self.api_client
        revisions, rows = self._review([song for part in parts for song in part])
        expected = {
            "songs": len(parts),
            "assignments": 1,
            **({"deletions": 1 if deleted else 0} if mode == "delta" else {}),
        }
        created = client.post(path=RUNS, data={"mode": mode, **revisions, "expected_parts": expected}, format="json")
        assert created.status_code == status.HTTP_201_CREATED, created.content
        run_id = created.data["run_id"]
        for part, songs in enumerate(parts):
            response = self._upload(run_id, part, _gzip_ndjson(songs), client)
            assert response.status_code == status.HTTP_200_OK, response.content
            assert response.data["count"] == len(songs)
        response = self._upload_assignments(run_id, rows, client)
        assert response.status_code == status.HTTP_200_OK, response.content
        if deleted:
            response = self._upload_deletions(run_id, deleted, client)
            assert response.status_code == status.HTTP_200_OK, response.content
        return run_id

    def _sync(self, *parts: list[dict], client=None, mode: str = "full", deleted: tuple[str, ...] = ()) -> dict:
        client = client or self.api_client
        run_id = self._create_run(*parts, client=client, mode=mode, deleted=deleted)
        response = client.post(path=f"{RUNS}{run_id}/commit/")
        assert response.status_code == status.HTTP_202_ACCEPTED, response.content
        task = self.api_client.get(path=reverse("song-list") + f"songs/import/{response.data['task_id']}/status/")
        assert task.data["status"] == "success", task.data
        return task.data["result"]

    def _playlist_tracks(self, genre) -> list[str]:
        return list(
            TrackPlaylistRel.objects.filter(playlist=genre.criteria_playlist)
            .order_by("track_id")
            .values_list("track__title", flat=True)
        )

    def test_import_creates_songs_with_and_without_video_or_genre(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        songs = [
            SONG,
            {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "No video", "youtube_video_id": None},
            {**SONG, "musicbrainz_recording_id": str(uuid.uuid4()), "title": "No genre", "genre_name": None},
            {**SONG, "musicbrainz_recording_id": str(uuid.uuid4()), "title": "Unknown", "genre_name": "Nope"},
        ]

        assert self._sync(songs[:2], songs[2:]) == {"imported": 4, "skipped": 0, "stepTimings": ANY}

        track = Song.objects.get(musicbrainz_recording_id=MBID)
        assert (track.title, track.youtube_video_id) == ("Comfortably Numb", "abc123defgh")
        assert [a.name for a in track.artists.all()] == ["Pink Floyd"]
        assert Song.objects.get(title="No video").youtube_video_id is None
        assert self._playlist_tracks(rock) == ["Comfortably Numb"]
        assert not SongImportStaging.objects.exists() and not BulkImportRun.objects.exists()

    def test_first_release_year_imported_updated_and_nullable(self):
        self.model_fixture_factory.create_genre("Rock")
        unknown_year = {**SONG, "musicbrainz_recording_id": OTHER_MBID}

        self._sync([{**SONG, "first_release_year": 1979}, unknown_year])

        def years():
            return dict(Song.objects.values_list("musicbrainz_recording_id", "first_release_year"))

        assert years() == {uuid.UUID(MBID): 1979, uuid.UUID(OTHER_MBID): None}

        self._sync([{**SONG, "first_release_year": 1980}, {**unknown_year, "first_release_year": 1975}])

        assert years() == {uuid.UUID(MBID): 1980, uuid.UUID(OTHER_MBID): 1975}

    def test_youtube_view_count_imported_updated_and_nullable(self):
        self.model_fixture_factory.create_genre("Rock")
        unknown_count = {**SONG, "musicbrainz_recording_id": OTHER_MBID}

        self._sync([{**SONG, "youtube_view_count": 1241}, unknown_count])

        def counts():
            return dict(Song.objects.values_list("musicbrainz_recording_id", "youtube_view_count"))

        assert counts() == {uuid.UUID(MBID): 1241, uuid.UUID(OTHER_MBID): None}

        self._sync([{**SONG, "youtube_view_count": 2**40}, {**unknown_count, "youtube_view_count": 7}])

        assert counts() == {uuid.UUID(MBID): 2**40, uuid.UUID(OTHER_MBID): 7}

    def test_regional_only_delta_preserves_playlist_memberships(self):
        self.model_fixture_factory.create_genre("Rock")
        song = {**SONG, "artist_musicbrainz_id": ARTIST_MBID}
        initial = {"mode": "allowed", "countries": ["FR"]}
        changed = {"mode": "blocked", "countries": ["AL"]}
        self._sync([{**song, "youtube_region_restriction": initial}])
        memberships = list(TrackPlaylistRel.objects.values_list("pk", flat=True))
        steps = self._steps(self._sync([{**song, "youtube_region_restriction": changed}], mode="delta"))
        assert steps["changed_song"] == steps["update_songs"] == 1
        assert Song.objects.get(musicbrainz_recording_id=MBID).youtube_region_restriction == changed
        assert list(TrackPlaylistRel.objects.values_list("pk", flat=True)) == memberships
        assert (
            self._steps(self._sync([{**song, "youtube_region_restriction": changed}], mode="delta"))["changed_song"]
            == 0
        )

    def test_locked_video_policy_changes_only_for_the_same_video(self):
        self.model_fixture_factory.create_genre("Rock")
        policy = {"mode": "allowed", "countries": ["FR"]}
        self._sync([SONG])
        Song.objects.update(is_manually_edited=True, youtube_unplayable_reason="private")
        self._sync([{**SONG, "youtube_region_restriction": policy}], mode="delta")
        song = Song.objects.get(musicbrainz_recording_id=MBID)
        assert song.youtube_region_restriction == policy
        assert song.youtube_unplayable_reason == "private"
        self._sync([{**SONG, "youtube_video_id": "zzzzzzzzzzz", "youtube_region_restriction": None}], mode="delta")
        song.refresh_from_db()
        assert song.youtube_video_id == SONG["youtube_video_id"]
        assert song.youtube_region_restriction == policy
        assert song.youtube_unplayable_reason == "private"

    def test_recording_count_imported_updated_and_nullable(self):
        self.model_fixture_factory.create_genre("Rock")
        without_count = {**SONG, "musicbrainz_recording_id": OTHER_MBID}

        self._sync([{**SONG, "recording_count": 12}, without_count])

        def counts():
            return dict(Song.objects.values_list("musicbrainz_recording_id", "recording_count"))

        assert counts() == {uuid.UUID(MBID): 12, uuid.UUID(OTHER_MBID): None}

        self._sync([{**SONG, "recording_count": None}, {**without_count, "recording_count": 2**31 - 1}])

        assert counts() == {uuid.UUID(MBID): None, uuid.UUID(OTHER_MBID): 2**31 - 1}

    def test_delta_run_changing_only_recording_count_updates_that_song(self):
        self.model_fixture_factory.create_genre("Rock")
        other = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other", "recording_count": 2}
        self._sync([{**SONG, "recording_count": 3}, other])

        steps = self._steps(self._sync([{**SONG, "recording_count": 40}], mode="delta"))

        assert steps["changed_song"] == steps["update_songs"] == 1
        assert steps["update_tracks"] == 0
        assert dict(Song.objects.values_list("title", "recording_count")) == {"Comfortably Numb": 40, "Other": 2}

    def _assert_views_count_matches_rels(self) -> dict[str, int]:
        def label(playlist: CriteriaPlaylist) -> str:
            return playlist.criteria.genre.name if playlist.criteria else "Genreless"

        expected: dict[str, int] = {}
        for rel in TrackPlaylistRel.objects.select_related(
            "playlist__criteria_playlist__criteria__genre", "track__song"
        ):
            name = label(rel.playlist.criteria_playlist)
            expected[name] = expected.get(name, 0) + (rel.track.song.youtube_view_count or 0)
        actual = {
            label(playlist): playlist.views_count
            for playlist in CriteriaPlaylist.objects.select_related("criteria__genre")
            if playlist.views_count or label(playlist) in expected
        }
        assert actual == expected
        # Rock and Pop have no descendants: the rollup must match their own playlist.
        views = dict(Genre.objects.annotate(total=genre_views_count()).values_list("_name", "total"))
        assert {name: total for name, total in views.items() if total} == {
            name: total for name, total in actual.items() if total and name != "Genreless"
        }
        return actual

    def test_playlist_views_count_follows_full_and_delta_runs_and_deletions(self):
        self.model_fixture_factory.create_genre("Rock")
        self.model_fixture_factory.create_genre("Pop")
        other = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other", "youtube_video_id": "othervideo1"}

        self._sync([{**SONG, "youtube_view_count": 10}, {**other, "youtube_view_count": 5}])
        assert self._assert_views_count_matches_rels() == {"Rock": 15}

        self._sync([{**SONG, "youtube_view_count": 30}, {**other, "genre_name": "Pop", "youtube_view_count": None}])
        assert self._assert_views_count_matches_rels() == {"Rock": 30, "Pop": 0}

        self._sync([{**other, "genre_name": "Pop", "youtube_view_count": 7}], mode="delta", deleted=(MBID,))
        assert self._assert_views_count_matches_rels() == {"Pop": 7}

        self._sync([{**SONG, "youtube_view_count": 4}])
        assert self._assert_views_count_matches_rels() == {"Rock": 4}

    def test_view_count_only_change_updates_playlist_and_trigger_is_active_again_after_merge(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        other = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other", "youtube_video_id": "othervideo1"}
        self._sync([{**SONG, "youtube_view_count": 10}, {**other, "youtube_view_count": 5}])

        self._sync([{**SONG, "youtube_view_count": 25}], mode="delta")

        assert self._assert_views_count_matches_rels() == {"Rock": 30}
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('grow.skip_views_count_song_update', true)")
            assert cursor.fetchone()[0] != "on"
            cursor.execute("SELECT current_setting('grow.song_genre_unchanged', true)")
            assert cursor.fetchone()[0] != "on"
        song = Song.objects.get(musicbrainz_recording_id=OTHER_MBID)
        Song.objects.update_instance(song, actor=None, youtube_view_count=100)
        assert CriteriaPlaylist.objects.get(criteria=rock).views_count == 125

    def _song_update_triggers(self, unchanged: bool) -> set[str]:
        song = Song.objects.get(musicbrainz_recording_id=MBID)
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT set_config('grow.song_genre_unchanged', %s, true)", ["on" if unchanged else "off"])
            cursor.execute(
                "EXPLAIN (ANALYZE, FORMAT JSON) UPDATE grow_song SET youtube_view_count = 42 WHERE track_id = %s",
                [song.pk],
            )
            plan = cursor.fetchone()[0]
            transaction.set_rollback(True)
        plan = json.loads(plan) if isinstance(plan, str) else plan
        return {trigger["Trigger Name"] for trigger in plan[0].get("Triggers", [])}

    def test_genre_statement_triggers_skip_song_updates_under_genre_unchanged_flag(self):
        self.model_fixture_factory.create_genre("Rock")
        self._sync([SONG])
        gated = {"genre_catalogue_s_update", "genre_membership_s_update", "sync_rel_genre_from_track"}

        assert gated <= self._song_update_triggers(unchanged=False)
        assert not gated & self._song_update_triggers(unchanged=True)

    def test_merge_sets_genre_unchanged_flag_for_update_songs_only(self):
        self.model_fixture_factory.create_genre("Rock")
        self._sync([SONG])
        flag_by_step: dict[str, str | None] = {}

        def recording_run_steps(cursor, steps, params):
            steps = list(steps)
            cursor.execute("SELECT current_setting('grow.song_genre_unchanged', true)")
            flag = cursor.fetchone()[0]
            for label, _ in steps:
                flag_by_step[label] = flag
            return run_steps(cursor, steps, params)

        with patch("grow.track.bulk_import.merge.run_steps", recording_run_steps):
            self._sync([{**SONG, "youtube_view_count": 3}], mode="delta")

        assert flag_by_step["update_songs"] == "on"
        assert flag_by_step["insert_songs"] != "on"

    def test_genre_change_under_genre_unchanged_flag_is_rejected(self):
        self.model_fixture_factory.create_genre("Rock")
        pop = self.model_fixture_factory.create_genre("Pop")
        self._sync([SONG])
        song = Song.objects.get(musicbrainz_recording_id=MBID)

        def move_song_under_flag() -> None:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SELECT set_config('grow.song_genre_unchanged', 'on', true)")
                cursor.execute("SELECT set_config('grow.membership_maintenance', 'on', true)")
                cursor.execute("UPDATE grow_song SET genre_id = %s WHERE track_id = %s", [pop.pk, song.pk])

        with pytest.raises(IntegrityError, match=r"grow\.song_genre_unchanged is on"):
            move_song_under_flag()

    def test_delta_moving_and_reviewing_songs_keeps_rels_and_counts_exact(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        pop = self.model_fixture_factory.create_genre("Pop")
        other = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other", "youtube_video_id": "othervideo1"}
        self._sync([{**SONG, "youtube_view_count": 10}, {**other, "youtube_view_count": 5}])

        self._sync(
            [{**SONG, "genre_name": "Pop", "youtube_view_count": 20}, {**other, "youtube_view_count": 6}], mode="delta"
        )

        assert self._playlist_tracks(rock) == ["Other"]
        assert self._playlist_tracks(pop) == [SONG["title"]]
        assert self._assert_views_count_matches_rels() == {"Rock": 6, "Pop": 20}
        counts = self._assert_catalogue_counts_exact()
        assert (counts[rock.pk], counts[pop.pk]) == (1, 1)

    def test_playlist_views_count_follows_playability_and_video_change(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        self._sync([{**SONG, "youtube_view_count": 10}])
        self._sync([{**SONG, "youtube_view_count": 10, "youtube_video_id": None}])
        assert self._assert_views_count_matches_rels() == {}

        self._sync([{**SONG, "youtube_view_count": 10}])
        song = Song.objects.get(musicbrainz_recording_id=MBID)
        Song.objects.update_instance(song, actor=None, youtube_video_id="newvideo001", youtube_view_count=None)

        assert CriteriaPlaylist.objects.get(criteria=rock).views_count == 0
        self._assert_views_count_matches_rels()

    def test_import_accepts_musicbrainz_length_title_and_artist(self):
        self.model_fixture_factory.create_genre("Rock")
        song = {**SONG, "title": "t" * 1059, "artist": "a" * 1018}

        assert self._sync([song]) == {"imported": 1, "skipped": 0, "stepTimings": ANY}

        track = Song.objects.get(musicbrainz_recording_id=MBID)
        assert track.title == song["title"]
        assert [a.name for a in track.artists.all()] == [song["artist"]]

    def test_import_resolves_genre_case_insensitively_into_ascendant_playlists(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        prog = self.model_fixture_factory.create_genre("Progressive Rock", parent=rock)

        self._sync([{**SONG, "genre_name": "progressive rock"}])

        assert self._playlist_tracks(prog) == self._playlist_tracks(rock) == ["Comfortably Numb"]

    def test_import_lists_song_in_every_graph_ancestor_playlist(self):
        music = self.model_fixture_factory.create_genre("Music", tree_name="regional")
        rock = self.model_fixture_factory.create_genre("Rock", parent=music, tree_name="regional")
        jazz = self.model_fixture_factory.create_genre("Jazz", tree_name="regional")
        fusion = self.model_fixture_factory.create_genre("Fusion", parent=rock, tree_name="regional")
        link_extra_parents(fusion, jazz)
        pop = self.model_fixture_factory.create_genre("Pop")

        self._sync([{**SONG, "genre_name": "Fusion"}])

        for genre in (fusion, rock, jazz, music):
            assert self._playlist_tracks(genre) == ["Comfortably Numb"], genre.name
        assert self._playlist_tracks(pop) == []

    def test_reimport_updates_in_place_and_moves_playlists(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        pop = self.model_fixture_factory.create_genre("Pop")
        self._sync([SONG, {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other"}])
        track = Song.objects.get(musicbrainz_recording_id=MBID)

        self._sync(
            [
                {**SONG, "genre_name": "Pop", "youtube_unplayable_reason": "not_embeddable"},
                {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other"},
            ]
        )

        moved = Song.objects.get(musicbrainz_recording_id=MBID)
        assert (moved.uuid, moved.youtube_unplayable_reason) == (track.uuid, "not_embeddable")
        assert self._playlist_tracks(rock) == ["Other"]
        assert self._playlist_tracks(pop) == []
        assert list(
            TrackPlaylistRel.objects.filter(playlist=rock.criteria_playlist).values_list("position", flat=True)
        ) == [None]

    def test_playability_change_adds_or_drops_rels(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        prog = self.model_fixture_factory.create_genre("Progressive Rock", parent=rock)
        third = {**SONG, "musicbrainz_recording_id": str(uuid.uuid4()), "title": "Third", "genre_name": "Rock"}
        other = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other", "youtube_video_id": None}
        self._sync([{**SONG, "genre_name": "Progressive Rock"}, other, third])
        assert sorted(self._playlist_tracks(rock)) == ["Comfortably Numb", "Third"]

        self._sync([{**SONG, "genre_name": "Progressive Rock", "youtube_video_id": None}, other, third])
        assert self._playlist_tracks(rock) == ["Third"]
        assert self._playlist_tracks(prog) == []
        assert list(
            TrackPlaylistRel.objects.filter(playlist=rock.criteria_playlist).values_list("position", flat=True)
        ) == [None]

        self._sync(
            [
                SONG,
                {**other, "youtube_video_id": "zzz123defgh"},
                {**third, "youtube_unplayable_reason": "not_embeddable"},
            ]
        )
        assert sorted(self._playlist_tracks(rock)) == ["Comfortably Numb", "Other"]
        assert self._playlist_tracks(prog) == []

    def _in_track_id_order(self, titles: list[str]) -> list[str]:
        return list(Song.objects.filter(title__in=titles).order_by("pk").values_list("title", flat=True))

    def _genreless_tracks(self) -> list[str]:
        return list(
            TrackPlaylistRel.objects.filter(playlist=GenrePlaylist.objects.get(criteria=None))
            .order_by("track_id")
            .values_list("track__title", flat=True)
        )

    def test_genreless_playlist_follows_genre_and_playability(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        playable = {**SONG, "genre_name": None}
        no_video = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "No video", "genre_name": None}
        no_video["youtube_video_id"] = None
        rocker = {**SONG, "musicbrainz_recording_id": str(uuid.uuid4()), "title": "Rocker"}
        self._sync([playable, no_video, rocker])
        assert self._genreless_tracks() == ["Comfortably Numb"]

        self._sync([playable, {**no_video, "youtube_video_id": "zzz123defgh"}, {**rocker, "genre_name": None}])
        assert self._genreless_tracks() == self._in_track_id_order(["Comfortably Numb", "No video", "Rocker"])
        assert self._playlist_tracks(rock) == []

        self._sync(
            [
                {**playable, "youtube_unplayable_reason": "private"},
                {**no_video, "youtube_video_id": "zzz123defgh", "genre_name": "Rock"},
                {**rocker, "genre_name": None},
            ]
        )
        assert self._genreless_tracks() == ["Rocker"]
        assert self._playlist_tracks(rock) == ["No video"]
        assert list(
            TrackPlaylistRel.objects.filter(playlist=GenrePlaylist.objects.get(criteria=None)).values_list(
                "position", flat=True
            )
        ) == [None]

    def _genre_rel_rows(self, genre) -> dict[int, tuple[int | None, int]]:
        """Position and row version of each rel; an UPDATE of a row changes its xmin."""
        rels = TrackPlaylistRel.objects.filter(playlist=genre.criteria_playlist).extra(
            select={"xmin": "xmin::text::bigint"}
        )
        return {rel.pk: (rel.position, rel.xmin) for rel in rels}

    def test_merge_adding_a_member_updates_no_other_rel(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        self._sync([SONG, {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other"}])
        before = self._genre_rel_rows(rock)

        self._sync(
            [
                SONG,
                {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other"},
                {**SONG, "musicbrainz_recording_id": str(uuid.uuid4()), "title": "Third"},
            ]
        )

        after = self._genre_rel_rows(rock)
        assert {pk: after[pk] for pk in before} == before
        [added] = after.keys() - before.keys()
        assert after[added][0] is None

    @staticmethod
    def _steps(result: dict) -> dict[str, int]:
        return {timing["label"]: timing["rowcount"] for timing in result["stepTimings"]}

    def test_unchanged_rerun_writes_nothing_and_keeps_playlists(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        songs = [
            {**SONG, "artist_musicbrainz_id": ARTIST_MBID},
            {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other", "artist_musicbrainz_id": ARTIST_MBID},
        ]
        self._sync(songs)
        before = self._playlist_tracks(rock)

        steps = self._steps(self._sync(songs))

        assert steps["changed_song"] == 0
        assert steps["update_tracks"] == steps["update_songs"] == steps["insert_track_artists"] == 0
        assert self._playlist_tracks(rock) == before

    def test_merges_keep_song_search_in_sync(self):
        self.model_fixture_factory.create_genre("Rock")
        other = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Money"}
        rebuild_song_search()
        no_drift = {"missing": 0, "orphaned": 0, "stale": 0}

        self._sync([SONG, other])
        assert SongSearch.objects.count() == 2 and SongSearch.objects.drift() == no_drift

        steps = self._steps(self._sync([SONG, other]))
        assert steps["upsert_song_search"] == 0

        self._sync([{**SONG, "title": "Comfortably Numb (Live)", "artist": "Roger Waters", "genre_name": None}])
        assert SongSearch.objects.count() == 1 and SongSearch.objects.drift() == no_drift
        (row,) = SongSearch.objects.all()
        assert (row.title_key, row.has_genre) == ("comfortably numb live", False)
        assert [s.title for s in SongSearch.objects.search("waters numb", 8)] == ["Comfortably Numb (Live)"]

    def test_merges_keep_artist_song_in_sync(self):
        self.model_fixture_factory.create_genre("Rock")
        other = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Money"}
        rebuild_artist_song()
        no_drift = {"missing": 0, "orphaned": 0, "stale": 0}

        self._sync([SONG, other])
        assert ArtistSong.objects.count() == 2 and ArtistSong.objects.drift() == no_drift

        steps = self._steps(self._sync([SONG, other]))
        assert steps["upsert_artist_song"] == 0

        self._sync([{**SONG, "title": "Comfortably Numb (Live)", "artist": "Roger Waters"}])
        assert ArtistSong.objects.count() == 1 and ArtistSong.objects.drift() == no_drift
        assert ArtistSong.objects.get().title == "Comfortably Numb (Live)"

    def test_unbuilt_artist_song_projection_is_built_after_the_merge(self):
        self.model_fixture_factory.create_genre("Rock")

        result = self._sync([SONG])

        assert not {"upsert_artist_song", "delete_artist_song"} & {t["label"] for t in result["stepTimings"]}
        assert ArtistSongState.load().ready
        assert ArtistSong.objects.count() == 1
        assert ArtistSong.objects.drift() == {"missing": 0, "orphaned": 0, "stale": 0}

    def test_unbuilt_projection_is_built_in_bulk_after_the_merge(self):
        self.model_fixture_factory.create_genre("Rock")
        other = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Money"}

        result = self._sync([SONG, other])

        assert not {"upsert_song_search", "delete_song_search"} & {t["label"] for t in result["stepTimings"]}
        assert SongSearchState.load().ready
        assert SongSearch.objects.count() == 2
        assert SongSearch.objects.drift() == {"missing": 0, "orphaned": 0, "stale": 0}

    def test_bulk_build_is_queued_only_when_the_projection_is_not_built(self):
        self.model_fixture_factory.create_genre("Rock")
        with patch("grow.song_search.rebuild.async_task") as queued:
            self._sync([SONG])
            queued.assert_called_once()
            assert queued.call_args.kwargs["only_if_not_ready"] is True
            rebuild_song_search()
            queued.reset_mock()
            self._sync([SONG, {**SONG, "musicbrainz_recording_id": OTHER_MBID}])
            queued.assert_not_called()

    def test_single_change_of_each_kind_is_the_only_one_carried(self):
        self.model_fixture_factory.create_genre("Rock")
        pop = self.model_fixture_factory.create_genre("Pop")
        base = {**SONG, "artist_musicbrainz_id": ARTIST_MBID}
        other_artist = "11111111-2222-4333-8444-555555555555"
        changes = {
            "title": {"title": "Renamed"},
            "genre": {"genre_name": "Pop"},
            "video": {"youtube_video_id": "zzz123defgh"},
            "playability": {"youtube_unplayable_reason": "private"},
            "year": {"first_release_year": 1979},
            "views": {"youtube_view_count": 7},
            "recordings": {"recording_count": 5},
            "artist": {"artist_musicbrainz_id": other_artist, "artist": "Roger Waters"},
        }
        for name, change in changes.items():
            with self.subTest(name):
                self._sync([base, {**base, "musicbrainz_recording_id": OTHER_MBID, "title": "Other"}])

                steps = self._steps(
                    self._sync([{**base, **change}, {**base, "musicbrainz_recording_id": OTHER_MBID, "title": "Other"}])
                )

                assert steps["changed_song"] == 1
                # Only an artist change re-syncs track artists: an unchanged MBID would re-sync to the same artist.
                assert steps["current_artist"] == steps["desired_artist"] == (1 if name == "artist" else 0)
                changed = Song.objects.get(musicbrainz_recording_id=MBID)
                assert Song.objects.exclude(pk=changed.pk).get().title == "Other"
                if name == "artist":
                    assert [a.musicbrainz_artist_id for a in changed.artists.all()] == [uuid.UUID(other_artist)]
                self._sync([base, {**base, "musicbrainz_recording_id": OTHER_MBID, "title": "Other"}])

    def test_track_with_an_extra_artist_is_resynced_to_its_one_mbid_artist(self):
        self.model_fixture_factory.create_genre("Rock")
        song = {**SONG, "artist_musicbrainz_id": ARTIST_MBID}
        self._sync([song])
        Song.objects.get().artists.add(self.model_fixture_factory.create_artist("Roger Waters"))

        steps = self._steps(self._sync([song]))

        assert steps["changed_song"] == steps["delete_track_artists"] == 1
        assert [a.musicbrainz_artist_id for a in Song.objects.get().artists.all()] == [uuid.UUID(ARTIST_MBID)]

    def test_genre_change_writes_one_time_ordered_history_entry_and_unchanged_rerun_none(self):
        self.model_fixture_factory.create_genre("Rock")
        self.model_fixture_factory.create_genre("Pop")
        changed = {**SONG, "genre_name": "Pop"}
        self._sync([SONG])
        history = HistoryEntry.objects.filter(
            content_uuid=Song.objects.get().uuid, action=HistoryAction.GENRE_CHANGED
        ).values_list("uuid", "old_value", "new_value")
        before = set(history.all())
        started_ms = time.time_ns() // 1_000_000

        assert self._steps(self._sync([changed], mode="delta"))["insert_history"] == 1

        ended_ms = time.time_ns() // 1_000_000
        [(entry_uuid, old, new)] = set(history.all()) - before
        assert (entry_uuid.version, old, new) == (7, "Rock", "Pop")
        assert started_ms <= int.from_bytes(entry_uuid.bytes[:6]) <= ended_ms
        assert self._steps(self._sync([changed], mode="delta"))["insert_history"] == 0

    def test_delta_run_compares_artists_of_its_own_tracks_only(self):
        self.model_fixture_factory.create_genre("Rock")
        base = {**SONG, "artist_musicbrainz_id": ARTIST_MBID}
        self._sync([base, {**base, "musicbrainz_recording_id": OTHER_MBID, "title": "Other"}])

        assert self._steps(self._sync([base], mode="delta"))["changed_song"] == 0
        other_artist = "11111111-2222-4333-8444-555555555555"
        steps = self._steps(self._sync([{**base, "artist_musicbrainz_id": other_artist}], mode="delta"))

        assert steps["changed_song"] == 1
        assert [a.musicbrainz_artist_id for a in Song.objects.get(musicbrainz_recording_id=MBID).artists.all()] == [
            uuid.UUID(other_artist)
        ]

    def test_locked_track_keeps_its_genre_and_is_not_carried(self):
        self.model_fixture_factory.create_genre("Rock")
        self._sync([{**SONG, "artist_musicbrainz_id": ARTIST_MBID}])
        Song.objects.update(is_manually_edited=True)

        steps = self._steps(self._sync([{**SONG, "artist_musicbrainz_id": ARTIST_MBID, "genre_name": "Pop"}]))

        assert steps["changed_song"] == 0

    def test_stale_tracks_deleted_but_locked_kept_with_their_genre(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        pop = self.model_fixture_factory.create_genre("Pop")
        locked = self.model_fixture_factory.create_song(
            title="Locked", genre=pop, musicbrainz_recording_id=OTHER_MBID, is_manually_edited=True
        )
        self.model_fixture_factory.create_song(title="Locked absent", genre=pop, is_manually_edited=True)
        self.model_fixture_factory.create_song(title="Stale", genre=rock, youtube_video_id="stalevideo1")
        install_graph_from_parents()

        self._sync([SONG, {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Renamed"}])

        titles = sorted(Song.objects.values_list("title", flat=True))
        assert titles == ["Comfortably Numb", "Locked absent", "Renamed"]
        locked.refresh_from_db()
        assert (locked.title, locked.membership_genre_id) == ("Renamed", pop.pk)

    def test_merge_reports_step_timings(self):
        timings = self._sync([SONG])["stepTimings"]

        assert timings[0]["label"] == "song_import"
        assert all({"label", "rowcount", "ms"} == timing.keys() for timing in timings)

    def test_partial_merge_failure_rolls_back_catalogue_and_membership(self):
        self.model_fixture_factory.create_genre("Rock")
        self.model_fixture_factory.create_genre("Pop")
        self._sync([SONG])
        selection_counts.rebuild()
        run_id = self._create_run([{**SONG, "genre_name": "Pop", "title": "Changed"}])
        observed = []

        def fail_after_track_update(cursor, steps, params):
            timings = []
            for label, sql in steps:
                timings.extend(run_steps(cursor, [(label, sql)], params))
                if label == "update_tracks":
                    observed.append(Song.objects.get(musicbrainz_recording_id=MBID).title)
                    assert verify_catalogue_counts()["catalogue"].valid
                    raise ValueError("Injected partial merge failure")
            return timings

        with patch("grow.track.bulk_import.merge.run_steps", side_effect=fail_after_track_update):
            response = self.api_client.post(path=f"{RUNS}{run_id}/commit/")
        # Under synchronous django-q test settings the worker exception reaches commit.
        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        attempt = ImportAttempt.objects.get(run_id=run_id)
        assert attempt.state == ImportAttempt.State.FAILED
        assert not attempt.data_applied
        assert observed == ["Changed"]
        valid, report = check_selection_counts()
        assert valid, report
        assert Song.objects.get(musicbrainz_recording_id=MBID).title == SONG["title"]
        assert all(report.valid for report in verify_catalogue_counts().values())
        assert stored_membership_bucket_counts() == membership_bucket_counts()

    def test_missing_genreless_playlist_then_merge_fails_and_commits_nothing(self):
        run_id = self._create_run([SONG])
        GenrePlaylist.objects.filter(criteria=None).delete()

        response = self.api_client.post(path=f"{RUNS}{run_id}/commit/")

        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        assert ImportAttempt.objects.get(run_id=run_id).state == ImportAttempt.State.FAILED
        assert not Song.objects.exists()

    def test_delta_run_upserts_without_deleting_unlisted_tracks(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        self.model_fixture_factory.create_song(title="Unlisted", genre=rock, youtube_video_id="stalevideo1")

        self._sync([SONG], mode="delta")
        result = self._sync([{**SONG, "title": "Renamed"}], mode="delta")

        assert result == {"imported": 1, "skipped": 0, "stepTimings": ANY}
        assert sorted(Song.objects.values_list("title", flat=True)) == ["Renamed", "Unlisted"]

    def test_delta_run_deletes_only_listed_unlocked_tracks(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        third = "5d2f8f7e-1f0a-4a3b-8f7e-0a1b2c3d4e5f"
        self._sync(
            [
                SONG,
                {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other", "youtube_video_id": "othervideo1"},
                {**SONG, "musicbrainz_recording_id": third, "title": "Third", "youtube_video_id": "thirdvideo1"},
            ]
        )
        Song.objects.filter(musicbrainz_recording_id=OTHER_MBID).update(is_manually_edited=True)
        self.model_fixture_factory.create_song(title="Unlisted", genre=rock, youtube_video_id="stalevideo1")

        self._sync([], mode="delta", deleted=(MBID, OTHER_MBID))

        assert sorted(Song.objects.values_list("title", flat=True)) == ["Other", "Third", "Unlisted"]

    def test_delta_run_with_nothing_to_do_succeeds(self):
        self.model_fixture_factory.create_song(title="Kept", genre=None)

        assert self._sync([], mode="delta") == {"imported": 0, "skipped": 0, "stepTimings": ANY}
        assert Song.objects.count() == 1

    def test_legacy_track_adopted_by_video_id(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        legacy = self.model_fixture_factory.create_song(
            title="Comfortably Numb", genre=rock, youtube_video_id="abc123defgh"
        )

        self._sync([SONG])
        self._sync([{**SONG, "youtube_video_id": "xyz789uvwab"}])

        track = Song.objects.get()
        assert (track.uuid, track.youtube_video_id) == (legacy.uuid, "xyz789uvwab")

    def test_reuploaded_part_replaces_its_rows(self):
        self.model_fixture_factory.create_genre("Rock")
        run_id = self._open_run()
        self._upload(run_id, 0, _gzip_ndjson([{**SONG, "title": "First"}]))

        assert self._upload(run_id, 0, _gzip_ndjson([SONG])).data["count"] == 1

        assert list(SongImportStaging.objects.values_list("title", flat=True)) == ["Comfortably Numb"]

    def test_invalid_part_then_400_and_nothing_staged(self):
        run_id = self._open_run()
        invalid = [
            b"not gzip",
            _gzip_ndjson([{**SONG, "musicbrainz_recording_id": None}]),
            _gzip_ndjson([{**SONG, "youtube_unplayable_reason": "bogus"}]),
            _gzip_ndjson([{**SONG, "title": "x" * (settings.TRACK_TITLE_LEN_MAX + 1)}]),
            _gzip_ndjson([{k: v for k, v in SONG.items() if k != "artist"}]),
            _gzip_ndjson([{**SONG, "first_release_year": "1979"}]),
            _gzip_ndjson([{**SONG, "first_release_year": True}]),
            _gzip_ndjson([{**SONG, "first_release_year": -1}]),
            _gzip_ndjson([{**SONG, "youtube_view_count": -1}]),
            _gzip_ndjson([{**SONG, "youtube_view_count": "12"}]),
            _gzip_ndjson([{**SONG, "youtube_view_count": True}]),
            _gzip_ndjson([{**SONG, "youtube_view_count": 2**63}]),
            _gzip_ndjson([{k: v for k, v in SONG.items() if k != "first_release_year"}]),
            _gzip_ndjson([{**SONG, "genre_wikidata_id": "rock"}]),
            _gzip_ndjson([{**SONG, "genre_wikidata_id": ""}]),
            _gzip_ndjson([{**SONG, "recording_count": 0}]),
            _gzip_ndjson([{**SONG, "recording_count": "3"}]),
            _gzip_ndjson([{**SONG, "recording_count": True}]),
            _gzip_ndjson([{**SONG, "recording_count": 2**31}]),
            _gzip_ndjson([{**SONG, "recording_count": -1}]),
            _gzip_ndjson([{**SONG, "recording_count": 1.5}]),
            _gzip_ndjson([{**SONG, "recording_count": 3.0}]),
            gzip.compress(b"{not json\n"),
        ]

        codes = [self._upload(run_id, 0, body).status_code for body in invalid]

        assert codes == [status.HTTP_400_BAD_REQUEST] * len(invalid)
        assert not SongImportStaging.objects.exists()

    def test_empty_run_fails_and_keeps_tracks(self):
        self.model_fixture_factory.create_song(title="Kept", genre=None)
        run_id = self._open_run()

        response = self.api_client.post(path=f"{RUNS}{run_id}/commit/")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert list(Song.objects.values_list("title", flat=True)) == ["Kept"]
        assert BulkImportRun.objects.get(pk=run_id).committed_on is None

    def test_tag_name_is_not_a_genre(self):
        self.model_fixture_factory.create_tag("Rock")

        assert self._sync([SONG]) == {"imported": 1, "skipped": 0, "stepTimings": ANY}

    def test_pipeline_commit_recorded_and_admin_not(self):
        self.model_fixture_factory.create_genre("Rock")
        unmatched = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "genre_name": "Unknown"}

        self._sync([SONG, unmatched])
        assert not ImportRun.objects.exists()
        self._sync([SONG, unmatched], client=self.pipeline)

        assert list(ImportRun.objects.values_list("kind", "count", "skipped_count")) == [("songs", 2, 0)]
        timings = {step["label"]: step for step in ImportRun.objects.get().step_timings}
        assert timings["song_import"]["rowcount"] == 2
        assert {"insert_tracks", "insert_history"} <= timings.keys()

    def test_stale_essential_track_removed_from_genre_essentials(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        stale = self.model_fixture_factory.create_song(title="Stale", genre=rock, youtube_video_id="stalevideo1")
        add_essential_song(rock, stale)

        self._sync([SONG])

        assert not Song.objects.filter(pk=stale.pk).exists()
        assert not rock.essential_songs.exists()

    def test_artist_upserted_on_mbid_adopting_legacy_name_match_and_links_resynced(self):
        self.model_fixture_factory.create_genre("Rock")
        legacy = self.model_fixture_factory.create_artist("Pink Floyd")
        song = {**SONG, "artist_musicbrainz_id": ARTIST_MBID}

        self._sync([song])
        track = Song.objects.get()
        assert [(a.pk, a.musicbrainz_artist_id) for a in track.artists.all()] == [(legacy.pk, uuid.UUID(ARTIST_MBID))]

        self._sync([{**song, "artist": "The Pink Floyd"}, {**SONG, "musicbrainz_recording_id": OTHER_MBID}])

        # Same MBID: the song keeps its artist whatever the credited name; no MBID: matched on name, MBID-less only.
        assert [a.pk for a in Song.objects.get(pk=track.pk).artists.all()] == [legacy.pk]
        namesake = Song.objects.exclude(pk=track.pk).get().artists.get()
        assert (namesake.name, namesake.musicbrainz_artist_id) == ("Pink Floyd", None)
        self._sync([{**song, "artist_musicbrainz_id": None, "artist": "Syd Barrett"}])
        assert [a.name for a in Song.objects.get().artists.all()] == ["Syd Barrett"]
        assert Artist.objects.filter(pk=legacy.pk).exists()

    def test_artist_recording_count_tracks_all_songs(self):
        self.model_fixture_factory.create_genre("Rock")
        playable = {**SONG, "artist_musicbrainz_id": ARTIST_MBID}
        unplayable = {
            **playable,
            "musicbrainz_recording_id": OTHER_MBID,
            "youtube_video_id": None,
        }

        self._sync([playable, unplayable])
        assert Artist.objects.get(musicbrainz_artist_id=ARTIST_MBID).recording_count == 2

        self._sync([unplayable])
        assert Artist.objects.get(musicbrainz_artist_id=ARTIST_MBID).recording_count == 1

        self._sync([playable, unplayable])
        self._sync([{**unplayable, "youtube_video_id": "zzz123defgh"}])
        assert Artist.objects.get(musicbrainz_artist_id=ARTIST_MBID).recording_count == 1

        self._sync([{**playable, "artist_musicbrainz_id": None, "artist": "Syd Barrett"}])
        assert Artist.objects.get(musicbrainz_artist_id=ARTIST_MBID).recording_count == 0

    def _catalogue_counts(self) -> dict:
        return {
            **dict.fromkeys(GenrePlaylist.objects.filter().values_list("criteria_id", flat=True), 0),
            **stored_catalogue_bucket_counts(),
        }

    def _assert_catalogue_counts_exact(self) -> dict:
        stored = self._catalogue_counts()
        assert all(report.valid for report in verify_catalogue_counts().values())
        return stored

    def test_catalogue_count_follows_new_moved_and_unplayable_songs(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        pop = self.model_fixture_factory.create_genre("Pop")
        other = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other", "youtube_video_id": None}
        nameless = {**SONG, "musicbrainz_recording_id": str(uuid.uuid4()), "title": "Nameless", "genre_name": None}

        self._sync([SONG, other, nameless])
        counts = self._assert_catalogue_counts_exact()
        assert (counts[rock.pk], counts[pop.pk], counts[None]) == (2, 0, 1)

        self._sync([{**SONG, "youtube_unplayable_reason": "private"}, other, nameless])
        assert self._assert_catalogue_counts_exact()[rock.pk] == 2

        self._sync([{**SONG, "genre_name": "Pop"}, other, {**nameless, "genre_name": "Rock"}])
        counts = self._assert_catalogue_counts_exact()
        assert (counts[rock.pk], counts[pop.pk], counts[None]) == (2, 1, 0)

    def test_catalogue_count_drops_stale_songs_but_keeps_locked_ones(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        pop = self.model_fixture_factory.create_genre("Pop")
        self.model_fixture_factory.create_song(title="Locked", genre=pop, is_manually_edited=True)
        self.model_fixture_factory.create_song(title="Stale", genre=rock, youtube_video_id="stalevideo1")
        self.model_fixture_factory.create_song(title="Stale unplayable", genre=rock, youtube_video_id=None)

        self._sync([SONG])

        counts = self._assert_catalogue_counts_exact()
        assert (counts[rock.pk], counts[pop.pk]) == (1, 1)

    def test_catalogue_count_with_delta_run_and_deletions(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        pop = self.model_fixture_factory.create_genre("Pop")
        self._sync([SONG, {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other", "youtube_video_id": None}])

        self._sync([{**SONG, "genre_name": "Pop"}], mode="delta", deleted=(OTHER_MBID,))

        counts = self._assert_catalogue_counts_exact()
        assert (counts[rock.pk], counts[pop.pk]) == (0, 1)

    def test_catalogue_count_counts_an_adopted_legacy_song_once(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        self.model_fixture_factory.create_song(
            title="Legacy", genre=rock, youtube_video_id=SONG["youtube_video_id"], musicbrainz_recording_id=None
        )

        self._sync([SONG])

        assert self._assert_catalogue_counts_exact()[rock.pk] == 1

    def test_selection_counts_follow_full_delta_locked_and_deleted_songs(self):
        rock = self.model_fixture_factory.create_genre("Rock")
        self.model_fixture_factory.create_genre("Pop")
        self.model_fixture_factory.create_song("Locked", rock, is_manually_edited=True)
        selection_counts.rebuild()
        other = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other", "youtube_video_id": None}
        allowed = {**SONG, "youtube_region_restriction": {"mode": "allowed", "countries": ["FR"]}}
        for mode, songs, deleted in (
            ("full", [SONG, other], ()),
            ("delta", [{**allowed, "genre_name": "Pop"}], (OTHER_MBID,)),
            ("delta", [other], ()),
            ("delta", [], ()),
            ("full", [allowed], ()),
            ("delta", [], (MBID,)),
        ):
            result = self._sync(songs, mode=mode, deleted=deleted)
            assert "selection_counts" in self._steps(result)
            valid, report = check_selection_counts()
            assert valid, report

    def test_membership_buckets_follow_full_and_delta_sql_imports(self):
        self.model_fixture_factory.create_genre("Rock")
        self.model_fixture_factory.create_genre("Pop")
        other = {**SONG, "musicbrainz_recording_id": OTHER_MBID, "title": "Other"}
        for songs in (
            [SONG, other],
            [{**SONG, "genre_name": "Pop"}, other],
            [{**SONG, "genre_name": "Pop", "youtube_unplayable_reason": "private"}],
            [SONG, other],
        ):
            self._sync(songs)
            assert stored_membership_bucket_counts() == membership_bucket_counts()
        self._sync([{**SONG, "genre_name": "Pop"}], mode="delta", deleted=(OTHER_MBID,))
        assert stored_membership_bucket_counts() == membership_bucket_counts()
