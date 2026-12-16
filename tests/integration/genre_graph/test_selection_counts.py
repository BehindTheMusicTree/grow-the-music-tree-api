from concurrent.futures import ThreadPoolExecutor

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, IntegrityError, OperationalError, connection, transaction
from django.utils import timezone
from the_music_tree_genre_kit.genre_graph.models import GenreGraphAttribution, GenreGraphDataset, GenreGraphNode
from the_music_tree_genre_kit.track.Track import Track

from grow.genre_graph.service import reference_dataset, set_song_genre, write_song_attributions
from grow.genre_selection_counts import projection, sql_v1
from grow.genre_selection_counts.models import GenreSelectionAdjustment, GenreSelectionCount, GenreSelectionState
from grow.genre_selection_counts.verification import check
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.song.Song import Song
from tests.integration.criteria.test_reference_graph import assignment_revision, payload, reference_configuration
from tests.integration.genre_graph.test_grouped_counts_semantics import three_songs_at_one_node
from tests.integration.genre_graph.test_small_selection import PROVENANCE, songs
from tests.utils.ModelFixtureFactory import ModelFixtureFactory

pytestmark = pytest.mark.django_db(transaction=True)
COMMAND = "rebuild_genre_selection_counts"


def _assert_exact():
    valid, report = check()
    assert valid, report


def _base():
    return list(GenreSelectionCount.objects.values_list("catalogue", "unknown_playable", "default_playable"))


def _adjustments():
    return dict(GenreSelectionAdjustment.objects.values_list("country", "adjustment"))


def test_bootstrap_check_measure_and_repair(three_songs_at_one_node):
    assert not GenreSelectionState.objects.exists()
    assert "compute_ms" in call_command(COMMAND, "--measure")
    with pytest.raises(CommandError, match="current=False"):
        call_command(COMMAND, "--check")
    assert not GenreSelectionState.objects.exists()
    assert not GenreSelectionCount.objects.exists()
    call_command(COMMAND, "--if-stale")
    assert _base() == [(3, 2, 1)]
    assert _adjustments() == {"FR": 1}
    assert "differing_rows=0" in call_command(COMMAND, "--check")
    state = GenreSelectionState.objects.get()
    assert call_command(COMMAND, "--if-stale") == "already current"
    GenreSelectionAdjustment.objects.update(adjustment=-1)
    with pytest.raises(CommandError, match="differing_rows=2"):
        call_command(COMMAND, "--check")
    assert _adjustments() == {"FR": -1}
    assert GenreSelectionState.objects.get().rebuilt_on == state.rebuilt_on
    call_command(COMMAND, "--rebuild")
    _assert_exact()
    GenreSelectionState.objects.update(fingerprint="outdated")
    assert not check()[0]
    call_command(COMMAND, "--if-stale")
    _assert_exact()


def test_region_and_ownership_changes():
    projection.rebuild()
    factory = ModelFixtureFactory(None)
    song = factory.create_song("one", None)
    target = Song.objects.filter(pk=song.pk)
    for policy, counts, adjustments in (
        (None, (1, 1, 1), {}),
        ({"mode": "unrestricted", "countries": []}, (1, 1, 1), {}),
        ({"mode": "allowed", "countries": ["FR", "US", "FR"]}, (1, 1, 0), {"FR": 1, "US": 1}),
        ({"mode": "blocked", "countries": ["FR", "DE"]}, (1, 1, 1), {"FR": -1, "DE": -1}),
        ({"mode": "allowed", "countries": []}, (1, 0, 0), {}),
        ({"mode": "blocked", "countries": []}, (1, 1, 1), {}),
    ):
        target.update(youtube_region_restriction=policy)
        assert _base() == [counts]
        assert _adjustments() == adjustments
        _assert_exact()
    target.update(youtube_unplayable_reason="private")
    assert _base() == [(1, 0, 0)]
    owner = User.objects.create(username="private")
    Track.objects.filter(pk=song.pk).update(user=owner)
    assert not _base()
    _assert_exact()
    Track.objects.filter(pk=song.pk).update(user=None)
    target.update(youtube_unplayable_reason=None)
    assert _base() == [(1, 1, 1)]
    _assert_exact()


def test_attribution_writers_other_dataset_and_activation(songs):
    projection.rebuild()
    song = songs["dub"]
    target = Genre.objects.get(graph_node__identity="LOCAL:french-dub")
    set_song_genre(song, target, provenance=PROVENANCE)
    assert GenreSelectionCount.objects.get(node_id=target.graph_node_id).catalogue == 2
    _assert_exact()
    dataset = reference_dataset()
    write_song_attributions(
        song_id=song.pk,
        attributions={},
        expected_revision=dataset.revision,
        expected_membership_revision=dataset.membership_revision,
        expected_assignment_revision=assignment_revision(song.pk),
    )
    assert GenreSelectionCount.objects.get(node_id=None).catalogue == 2
    other = GenreGraphDataset.objects.create(key="other", contract_version=8, curation_exported_on=timezone.now())
    node = GenreGraphNode.objects.create(
        dataset=other, identity="LOCAL:elsewhere", is_umbrella=False, is_overview=False
    )
    GenreGraphAttribution.objects.create(dataset=other, track_id=song.pk, node=node)
    assert GenreSelectionCount.objects.get(node_id=target.graph_node_id).catalogue == 1
    _assert_exact()
    set_song_genre(songs["french dub"], None, provenance=PROVENANCE)
    GenreGraphNode.objects.filter(pk=target.graph_node_id).update(is_active=False)
    assert not GenreSelectionCount.objects.filter(node_id=target.graph_node_id).exists()
    GenreGraphNode.objects.filter(pk=target.graph_node_id).update(is_active=True)
    set_song_genre(song, target, provenance=PROVENANCE)
    _assert_exact()
    songs["french reggae"].delete()
    _assert_exact()


@pytest.mark.parametrize(
    "first", ["grow_song", "the_music_tree_genre_kit_track", "the_music_tree_genre_kit_genregraphattribution"]
)
def test_raw_delete_order_and_rollback(songs, first):
    projection.rebuild()
    song = songs["dub"]
    keys = {"grow_song": "track_id", Track._meta.db_table: "uuid", GenreGraphAttribution._meta.db_table: "track_id"}
    with transaction.atomic(), connection.cursor() as cursor:
        for table in [first, *sorted(keys.keys() - {first})]:
            cursor.execute(f"DELETE FROM {table} WHERE {keys[table]} = %s", [song.pk])
            _assert_exact()
        transaction.set_rollback(True)
    _assert_exact()


def test_attribution_key_move_and_cancelling_country_adjustments(songs):
    first, second = songs["dub"], songs["unassigned"]
    Song.objects.filter(pk=first.pk).update(youtube_region_restriction={"mode": "allowed", "countries": ["FR"]})
    Song.objects.filter(pk=second.pk).update(youtube_region_restriction={"mode": "blocked", "countries": ["FR"]})
    projection.rebuild()
    GenreGraphAttribution.objects.filter(track_id=first.pk).update(track_id=second.pk)
    _assert_exact()
    set_song_genre(second, None, provenance=PROVENANCE)
    assert not GenreSelectionAdjustment.objects.exists()
    _assert_exact()


def test_truncate_invalidates_and_rebuild_failure_rolls_back(songs, monkeypatch):
    projection.rebuild()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("TRUNCATE grow_song CASCADE")
        assert not GenreSelectionState.objects.exists()
        assert not _base()
        transaction.set_rollback(True)
    monkeypatch.setattr(projection, "PUBLISH", "SELECT 1")
    with pytest.raises(ValueError, match="conservation failed"):
        projection.rebuild()
    _assert_exact()
    GenreSelectionCount.objects.all().delete()
    with pytest.raises(IntegrityError), transaction.atomic():
        Song.objects.filter(pk=songs["dub"].pk).update(youtube_video_id=None)


def test_multi_source_cte_fails_closed(songs):
    projection.rebuild()
    with (
        pytest.raises(DatabaseError, match="one selection source"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            """WITH changed AS (
                UPDATE grow_song SET youtube_video_id = NULL WHERE track_id = %s RETURNING track_id
            ) DELETE FROM the_music_tree_genre_kit_genregraphattribution WHERE track_id IN (SELECT track_id FROM changed)""",
            [songs["dub"].pk],
        )
    _assert_exact()


def test_rollback_refuses_a_busy_reader_without_queuing_ddl():
    def try_rollback():
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '2s'")
                for statement in sql_v1.uninstall():
                    cursor.execute(statement)
                transaction.set_rollback(True)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM grow_song LIMIT 1")
        with pytest.raises(OperationalError, match="could not obtain lock"):
            pool.submit(try_rollback).result(timeout=5)


def test_video_writer_excludes_rebuild_until_commit(songs):
    projection.rebuild()

    def try_rebuild():
        try:
            projection.rebuild(lock_timeout_ms=100)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        Song.objects.filter(pk=songs["dub"].pk).update(youtube_video_id=None)
        with pytest.raises(OperationalError, match="lock timeout"):
            pool.submit(try_rebuild).result(timeout=5)
    _assert_exact()
