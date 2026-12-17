import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, OperationalError, connection, transaction
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel

from grow.artist_selection_counts import projection
from grow.artist_selection_counts import sql_v1 as sql
from grow.artist_selection_counts.models import ArtistSelectionCount, ArtistSelectionPolicy, ArtistSelectionState
from grow.artist_selection_counts.projection import MergeMaintenance, rebuild
from grow.artist_selection_counts.reader import projected_artist_exact_counts
from grow.artist_selection_counts.verification import check
from grow.genre_graph.service import reference_dataset, write_song_attributions
from tests.integration.criteria.test_reference_graph import assignment_revision, payload
from tests.integration.genre_graph.test_grouped_counts_semantics import three_songs_at_one_node
from tests.utils.ModelFixtureFactory import ModelFixtureFactory

pytestmark = pytest.mark.django_db(transaction=True)
COMMAND = "rebuild_artist_selection_counts"


PROVENANCE = {"decisionId": "test", "source": "fixture", "rationale": "Explicit test assignment"}


class _Rollback(Exception):
    pass


def _set_ready(ready=True):
    ArtistSelectionState.objects.update_or_create(
        pk=1, defaults={"ready": ready, "rebuilt_on": timezone.now(), "fingerprint": "test"}
    )


def _buckets(artist):
    return list(
        ArtistSelectionCount.objects.filter(artist_id=artist.uuid)
        .order_by("node_id")
        .values_list("node_id", "catalogue", "attemptable", "restricted")
    )


def test_smoke_credit_insert_and_delete_follow_the_triggers():
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("artist")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    _set_ready()
    song.artists.add(artist)
    assert _buckets(artist) == [(None, 1, 1, {})]
    song.artists.remove(artist)
    assert _buckets(artist) == []


def test_smoke_restricted_song_moves_through_the_dictionary():
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("artist")
    song = factory.create_song(
        "one",
        None,
        youtube_video_id="abcdefghijk",
        youtube_region_restriction={"mode": "allowed", "countries": ["FR"]},
    )
    _set_ready()
    song.artists.add(artist)
    [(node, catalogue, attemptable, restricted)] = _buckets(artist)
    assert (node, catalogue, attemptable) == (None, 1, 0)
    policy = ArtistSelectionPolicy.objects.get()
    assert policy.policy == {"mode": "allowed", "countries": ["FR"]}
    assert restricted == {str(policy.pk): 1}


def test_smoke_orm_song_delete_is_counted_once():
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("artist")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    _set_ready()
    song.artists.add(artist)
    assert _buckets(artist) == [(None, 1, 1, {})]
    song.delete()
    assert _buckets(artist) == []


def test_smoke_raw_delete_order_credit_then_song_is_counted_once():
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("artist")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    _set_ready()
    song.artists.add(artist)
    track_id = song.pk
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM the_music_tree_genre_kit_track_artists WHERE track_id = %s", [track_id])
        assert _buckets(artist) == []
        cursor.execute("DELETE FROM grow_song WHERE track_id = %s", [track_id])
    assert _buckets(artist) == []


def test_rebuild_matches_the_triggers_and_check_is_clean():

    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("artist")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    other = factory.create_song(
        "two",
        None,
        youtube_video_id="abcdefghijl",
        youtube_region_restriction={"mode": "allowed", "countries": ["FR"]},
    )
    song.artists.add(artist)
    other.artists.add(artist)
    _set_ready(False)
    summary = rebuild()
    assert summary.startswith("rebuilt")
    assert _buckets(artist)[0][1:3] == (2, 1)
    ok, report = check()
    assert ok, report


def test_insert_after_the_swap_uses_the_identity_default():

    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("artist")
    first = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    rebuild()
    first.artists.add(artist)
    second = factory.create_song("two", None, youtube_video_id="abcdefghijl")
    second.artists.add(artist)
    assert _buckets(artist) == [(None, 2, 2, {})]
    assert len(set(ArtistSelectionCount.objects.values_list("pk", flat=True))) == ArtistSelectionCount.objects.count()


def test_projected_reader_returns_counts_only_when_ready_and_current():

    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("artist")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    song.artists.add(artist)
    assert projected_artist_exact_counts(artist_id=artist.uuid, country=None) is None
    rebuild()
    assert projected_artist_exact_counts(artist_id=artist.uuid, country=None) == {None: (1, 1)}
    ArtistSelectionState.objects.filter(pk=1).update(fingerprint="stale")
    assert projected_artist_exact_counts(artist_id=artist.uuid, country=None) is None
    rebuild()
    ArtistSelectionCount.objects.filter(artist_id=artist.uuid).update(catalogue=7)
    assert projected_artist_exact_counts(artist_id=artist.uuid, country=None) == {None: (7, 1)}
    ok, _ = check()
    assert not ok


def test_merge_maintenance_applies_a_capture_taken_before_its_write():
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("artist")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    song.artists.add(artist)
    rebuild()
    assert _buckets(artist) == [(None, 1, 1, {})]
    # A write that bypasses the triggers: the merge's own capture and finish are what keep the buckets exact.
    with transaction.atomic(), connection.cursor() as cursor:
        maintenance = MergeMaintenance.begin(cursor)
        assert maintenance is not None
        maintenance.capture(f"SELECT track_id FROM grow_song WHERE track_id = '{song.pk}'", "test")
        cursor.execute("UPDATE grow_song SET youtube_video_id = NULL WHERE track_id = %s", [song.pk])
        entry = maintenance.finish()
    assert entry["invalidated"] is False and entry["label"] == "artist_selection_counts"
    assert _buckets(artist) == [(None, 1, 0, {})]
    ok, report = check()
    assert ok, report


@pytest.fixture
def artist_with_three_songs(three_songs_at_one_node, settings):
    # Every playability class of #827's fixture, credited to one artist; the viewer token makes country headers count.
    settings.VIEWER_CONTEXT_TOKEN = "trusted"
    artist = ModelFixtureFactory(None).create_artist("parity")
    for song in three_songs_at_one_node:
        song.artists.add(artist)
    return artist


def _grouped(artist, country):
    headers = {"HTTP_X_VIEWER_CONTEXT_TOKEN": "trusted"}
    if country:
        headers["HTTP_X_VIEWER_COUNTRY"] = country
    response = APIClient().get(reverse("genre-grouped-selection-counts"), {"artist": str(artist.uuid)}, **headers)
    assert response.status_code == 200, response.content[:300]
    return response.json()


@pytest.mark.parametrize("country", [None, "FR", "US", "XX"])
def test_artist_projection_answers_like_the_live_path(artist_with_three_songs, country):
    rebuild()
    projected = _grouped(artist_with_three_songs, country)
    assert projected["results"], projected
    ArtistSelectionState.objects.filter(pk=1).update(ready=False)
    live = _grouped(artist_with_three_songs, country)
    assert projected == live


def test_artist_without_songs_is_zero_and_falls_back_when_unbuilt(artist_with_three_songs):
    nobody = ModelFixtureFactory(None).create_artist("nobody")
    rebuild()
    unknown = APIClient().get(reverse("genre-grouped-selection-counts"), {"artist": str(nobody.uuid)})
    assert unknown.status_code == 200
    assert {(row["catalogueCount"], row["playableCount"]) for row in unknown.json()["results"]} == {(0, 0)}
    # Never 503: an unbuilt projection serves the same answer from songs.
    ArtistSelectionState.objects.filter(pk=1).delete()
    fallback = _grouped(artist_with_three_songs, "FR")
    assert fallback["results"]
    assert projected_artist_exact_counts(artist_id=artist_with_three_songs.uuid, country="FR") is None


def test_tampered_routine_falls_back_to_the_live_path(artist_with_three_songs):
    rebuild()
    projected = _grouped(artist_with_three_songs, "FR")
    # A replaced definition changes the fingerprint: the reader must not trust the buckets.
    ArtistSelectionState.objects.filter(pk=1).update(fingerprint="0" * 64)
    assert _grouped(artist_with_three_songs, "FR") == projected
    assert projected_artist_exact_counts(artist_id=artist_with_three_songs.uuid, country="FR") is None


def test_attribution_move_keeps_the_buckets_exact(artist_with_three_songs, three_songs_at_one_node):
    rebuild()
    song = three_songs_at_one_node[0]
    dataset = reference_dataset()
    write_song_attributions(
        song_id=song.pk,
        attributions={"LOCAL:roots": [PROVENANCE]},
        expected_revision=dataset.revision,
        expected_membership_revision=dataset.membership_revision,
        expected_assignment_revision=assignment_revision(song.pk),
    )
    ok, report = check()
    assert ok, report
    assert sum(catalogue for _, catalogue, _, _ in _buckets(artist_with_three_songs)) == 3


def test_one_statement_may_not_touch_two_sources():
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("multi")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    song.artists.add(artist)
    _set_ready()
    # A single statement's effects on credits and songs cannot be captured by one before/after comparison.
    with (
        pytest.raises(DatabaseError, match="one artist selection source"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            f"WITH gone AS (DELETE FROM {sql.CREDIT} WHERE track_id = %s RETURNING track_id) "
            "UPDATE grow_song SET youtube_video_id = NULL WHERE track_id = %s",
            [song.pk, song.pk],
        )


def _credit_then_roll_back(song, artist):
    with transaction.atomic():
        song.artists.add(artist)
        raise _Rollback


def test_rolled_back_credit_leaves_the_buckets_unchanged():
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("rolled")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    rebuild()
    before = _buckets(artist)
    with pytest.raises(_Rollback):
        _credit_then_roll_back(song, artist)
    assert _buckets(artist) == before == []
    ok, report = check()
    assert ok, report


def test_failed_conservation_rolls_back_the_swap(monkeypatch):
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("conserved")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    song.artists.add(artist)
    rebuild()
    state_before = ArtistSelectionState.objects.get(pk=1)
    # A bucket build that inflates every catalogue count must fail the conservation check before the swap.
    original = projection.sql.buckets
    monkeypatch.setattr(
        projection.sql,
        "buckets",
        lambda relation: (
            f"SELECT artist_id, node_id, catalogue + 1, attemptable, restricted FROM ({original(relation)}) b"
        ),
    )
    ArtistSelectionCount.objects.filter(artist_id=artist.uuid).update(catalogue=99)
    with pytest.raises(ValueError, match="conservation failed"):
        projection.rebuild()
    assert ArtistSelectionState.objects.get(pk=1).fingerprint == state_before.fingerprint
    assert _buckets(artist)[0][1] == 99
    assert not check()[0]


def test_credit_writer_excludes_rebuild_until_commit():
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("gate")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    rebuild()

    def try_rebuild():
        try:
            rebuild(lock_timeout_ms=100)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        song.artists.add(artist)
        with pytest.raises(OperationalError, match="lock timeout"):
            pool.submit(try_rebuild).result(timeout=5)
    assert check()[0]


@pytest.mark.parametrize("alias", sorted(sql.SOURCES))
def test_truncating_a_source_clears_the_state(alias):
    rebuild()
    assert ArtistSelectionState.objects.filter(pk=1, ready=True).exists()
    with connection.cursor() as cursor:
        cursor.execute(f"TRUNCATE {sql.SOURCES[alias]} CASCADE")
    # The reset trigger drops the state row: readers fall back to the songs until an operator rebuilds.
    assert not ArtistSelectionState.objects.filter(ready=True).exists()
    ok, _ = check()
    assert not ok


def _multi_source_statement(song, artist):
    # One statement that deletes a credit and updates a song: two sources in a single statement.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            f"WITH gone AS (DELETE FROM {sql.CREDIT} WHERE track_id = %s RETURNING track_id) "
            f"UPDATE {sql.SONG} SET youtube_video_id = NULL WHERE track_id = %s",
            [song.pk, song.pk],
        )


def test_reader_in_a_repeatable_read_snapshot_keeps_its_rows_across_a_rebuild():
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("snapshot")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    song.artists.add(artist)
    rebuild()
    # Corrupt the buckets on purpose: the rebuild must repair them while the reader keeps its pre-rebuild view.
    ArtistSelectionCount.objects.filter(artist_id=artist.uuid).update(catalogue=99)

    def rebuild_elsewhere():
        try:
            rebuild()
        finally:
            connection.close()

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        assert _buckets(artist) == [(None, 99, 1, {})]
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(rebuild_elsewhere).result(timeout=30)
        # Same snapshot after the rebuild committed: the old rows, never an empty table.
        assert _buckets(artist) == [(None, 99, 1, {})]
    assert _buckets(artist) == [(None, 1, 1, {})]


def test_a_track_delete_cannot_share_a_statement_with_its_credits():
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("cte")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    rebuild()
    song.artists.add(artist)
    with (
        pytest.raises(DatabaseError, match="one artist selection source"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            f"WITH c AS (DELETE FROM {sql.CREDIT} WHERE track_id = %s) DELETE FROM {sql.TRACK} WHERE uuid = %s",
            [song.pk, song.pk],
        )
    ok, report = check()
    assert ok, report


def test_track_then_credits_then_song_in_one_transaction_leaves_the_buckets_exact():
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("deferred")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    rebuild()
    song.artists.add(artist)
    # Each statement touches one source; the deferred foreign keys hold the intermediate state until commit.
    # Playlist rels are not a source: removed first, as the merge does.
    TrackPlaylistRel.objects.filter(track_id=song.pk).delete()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"DELETE FROM {sql.TRACK} WHERE uuid = %s", [song.pk])
        cursor.execute(f"DELETE FROM {sql.CREDIT} WHERE track_id = %s", [song.pk])
        cursor.execute(f"DELETE FROM {sql.SONG} WHERE track_id = %s", [song.pk])
    assert _buckets(artist) == []
    ok, report = check()
    assert ok, report


def _advisory_waiters():
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
        return cursor.fetchone()[0]


def test_multi_source_write_during_initial_publication_raises_after_the_gate(monkeypatch):
    factory = ModelFixtureFactory(None)
    artist = factory.create_artist("publishing")
    song = factory.create_song("one", None, youtube_video_id="abcdefghijk")
    song.artists.add(artist)
    # Not ready yet: the first publication is the one the writer must wait for.
    ArtistSelectionState.objects.filter(pk=1).delete()
    built = threading.Event()
    release = threading.Event()
    original = projection.sql.buckets

    def paused_buckets(relation):
        # Runs inside the publication, after it took the source gate: hold the gate until the writer queues on it.
        built.set()
        release.wait(timeout=30)
        return original(relation)

    monkeypatch.setattr(projection.sql, "buckets", paused_buckets)

    def publish():
        try:
            return rebuild()
        finally:
            connection.close()

    def write():
        try:
            _multi_source_statement(song, artist)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        publication = pool.submit(publish)
        try:
            assert built.wait(timeout=30)
            writer = pool.submit(write)
            deadline = time.monotonic() + 30
            while _advisory_waiters() == 0:
                assert time.monotonic() < deadline, "the writer never queued on the source gate"
                time.sleep(0.05)
        finally:
            release.set()
        publication.result(timeout=30)
        # The writer must read the readiness the publication committed, and refuse the two-source statement.
        with pytest.raises(DatabaseError, match="one artist selection source"):
            writer.result(timeout=30)
    ok, report = check()
    assert ok, report


def test_command_measures_builds_checks_and_repairs(artist_with_three_songs):
    assert "compute_ms" in call_command(COMMAND, "--measure")
    assert not ArtistSelectionState.objects.exists()
    with pytest.raises(CommandError):
        call_command(COMMAND, "--check")
    call_command(COMMAND, "--if-stale")
    assert call_command(COMMAND, "--if-stale") == "already current"
    assert _buckets(artist_with_three_songs)
    assert check()[0]
    exact = _buckets(artist_with_three_songs)
    ArtistSelectionCount.objects.filter(artist_id=artist_with_three_songs.uuid).update(catalogue=99)
    assert not check()[0]
    call_command(COMMAND, "--rebuild")
    assert check()[0]
    assert _buckets(artist_with_three_songs) == exact


def test_command_requires_exactly_one_mode():
    with pytest.raises(CommandError):
        call_command(COMMAND)
    with pytest.raises(CommandError):
        call_command(COMMAND, "--measure", "--rebuild")
