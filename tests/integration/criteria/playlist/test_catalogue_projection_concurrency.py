from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.db import OperationalError, ProgrammingError, close_old_connections, connection, transaction
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks
from the_music_tree_genre_kit.track.Track import Track

from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.bulk_import.ImportPart import ImportPart
from grow.genre_graph.closure import genre_selections
from grow.genre_music.catalogue_verification import (
    catalogue_bucket_counts,
    stored_catalogue_bucket_counts,
    verify_catalogue_counts,
)
from grow.genre_music.membership import membership_bucket_counts, stored_membership_bucket_counts
from grow.genre_music.summary import genre_playlist_summaries
from grow.genre_music.summary_inputs import clear_summary_inputs_cache
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.history.HistoryAction import HistoryAction
from grow.model.import_run.ImportRun import ImportRun
from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from grow.model.playlist.GenreCatalogueCount import GenreCatalogueCount
from grow.model.song.Song import Song
from grow.model.song.SongCurationManager import SongCurationManager
from grow.track.bulk_import import merge as song_merge
from grow.track.bulk_import.SongAssignmentStaging import SongAssignmentStaging
from grow.track.bulk_import.SongImportStaging import SongImportStaging
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_graph_from_parents, install_song_graph, move_song_genre
from tests.utils.staging import ensure_staging_partitions

pytestmark = [pytest.mark.django_db(transaction=True)]

MIGRATION_0115 = "grow.migrations.0115_maintain_genre_catalogue_counts"
# Later migrations attach their own triggers to 0115's functions; they are reversed (newest first) so the 0115 tests
# run against the schema 0115 installed into.
LATER_PROJECTION_MIGRATIONS = (
    "grow.migrations.0142_semantic_playlist_projection",
    "grow.migrations.0141_semantic_catalogue_projection",
)
# Relations an old source writer can hold. A NOWAIT failure on any other locked table
# (e.g. grow_criteria) comes from a lock holder that is not the writer under test.
WRITER_RELATION_LOCK_ERROR = (
    r'could not obtain lock on relation "(the_music_tree_genre_kit_track_playlist_rel|'
    r'the_music_tree_genre_kit_track|grow_song)"'
)


@pytest.fixture(scope="module", autouse=True)
def autovacuum_off_on_locked_tables(django_db_setup, django_db_blocker):
    # Autovacuum/autoanalyze takes SHARE UPDATE EXCLUSIVE locks on these small, constantly
    # truncated tables, which makes the migration's LOCK ... NOWAIT fail regardless of the code under test.
    tables = import_module(MIGRATION_0115).LOCKED_TABLES
    try:
        with django_db_blocker.unblock(), connection.cursor() as cursor:
            for table in tables:
                cursor.execute(f"ALTER TABLE {table} SET (autovacuum_enabled = false)")
            deadline = monotonic() + 10
            while True:
                cursor.execute(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE backend_type = 'autovacuum worker' AND datname = current_database()"
                )
                if cursor.fetchone()[0] == 0:
                    break
                if monotonic() >= deadline:
                    raise TimeoutError(
                        "An autovacuum worker is still running; locks on the tables under test are not stable"
                    )
                sleep(0.05)
        yield
    finally:
        with django_db_blocker.unblock(), connection.cursor() as cursor:
            for table in tables:
                cursor.execute(f"ALTER TABLE {table} RESET (autovacuum_enabled)")


def in_connection(operation):
    close_old_connections()
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '5s'")
                cursor.execute("SET LOCAL statement_timeout = '10s'")
            return operation()
    finally:
        close_old_connections()


@pytest.fixture
def catalogue():
    CriteriaType.objects.get_or_create(pk=0, defaults={"label": "genre"})
    GenreTreeVersion.objects.get_or_create(pk=1, defaults={"token": uuid4(), "closure_token": uuid4()})
    # Transaction tests flush the migration seeds. Establish their configuration explicitly.
    if not GenrePlaylist.objects.filter(user=None, criteria=None).exists():
        GenrePlaylist.objects.create(user=None, criteria=None, type_id=0)
    factory = ModelFixtureFactory(default_user=None)
    a, b, c = [factory.create_genre(name) for name in ("A", "B", "C")]
    song = factory.create_song("Song", genre=a)
    # The writers need a reference dataset; the tests move the song from this attributed state, rels included.
    install_graph_from_parents()
    return factory, a, b, c, song


EVIDENCE = {"decisionId": "import-test", "source": "fixture", "rationale": "Reviewed"}


def reviewed_import(catalogue, mode, target):
    """Stages a reviewed run assigning the catalogue's song to `target`; returns the run and the merge params."""
    _, a, b, c, song = catalogue
    mbid = uuid4()
    Song.objects.filter(pk=song.pk).update(musicbrainz_recording_id=mbid)
    dataset = install_song_graph({a: [song], b: [], c: []})
    dataset.refresh_from_db()
    run = BulkImportRun.objects.create(
        kind=ImportRun.Kind.SONGS,
        mode=mode,
        graph_revision=dataset.revision,
        membership_revision=dataset.membership_revision,
        expected_parts={"songs": 1, "assignments": 1, **({"deletions": 0} if mode == BulkImportRun.Mode.DELTA else {})},
    )
    ensure_staging_partitions(run.pk)
    SongImportStaging.objects.create(
        run_id=run.pk, part=0, musicbrainz_recording_id=mbid, title="Imported", artist="Artist"
    )
    SongAssignmentStaging.objects.create(
        run_id=run.pk, part=0, musicbrainz_recording_id=mbid, assignments={f"LOCAL:{target.pk}": [EVIDENCE]}
    )
    for stream in ("songs", "assignments"):
        ImportPart.objects.create(run=run, stream=stream, part=0, row_count=1, sha256="a" * 64)
    params = {
        "run": run.pk,
        "user": None,
        "genre_changed": HistoryAction.GENRE_CHANGED.value,
        "genre_type": CriteriaTypePks.GENRE.value,
        "content_type": ContentType.objects.get_for_model(Song).pk,
    }
    return run, params


def race(first, second):
    held, release, started, finished = Event(), Event(), Event(), Event()

    def hold():
        first()
        held.set()
        if not release.wait(5):
            raise TimeoutError("Test did not release source writer")

    def wait():
        started.set()
        second()
        finished.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(in_connection, hold)
        try:
            if not held.wait(5):
                writer.result(timeout=1)  # surface the writer's own failure
                raise AssertionError("Source writer never held the lock")
            contender = pool.submit(in_connection, wait)
            assert started.wait(5)
            assert not finished.wait(0.1), "Source exclusion was bypassed"
        finally:
            release.set()
        writer.result(timeout=10)
        contender.result(timeout=10)
    assert stored_catalogue_bucket_counts() == catalogue_bucket_counts()
    assert stored_membership_bucket_counts() == membership_bucket_counts()


@pytest.mark.parametrize("action", ["move", "delete"])
@pytest.mark.parametrize("rollback_first", [False, True])
@pytest.mark.parametrize("rollback_second", [False, True])
def test_managed_stale_move_move_and_move_delete(catalogue, action, rollback_first, rollback_second):
    _, _, b, c, song = catalogue
    stale = Song.objects.get(pk=song.pk)

    def first():
        move_song_genre(song, b)
        transaction.set_rollback(rollback_first)

    def second():
        if action == "move":
            move_song_genre(stale, c)
        else:
            Song.objects.delete_instance(stale)
        transaction.set_rollback(rollback_second)

    race(first, second)
    assert all(report.valid for report in verify_catalogue_counts().values())


@pytest.mark.parametrize("source", ["child_insert", "child_delete", "move", "delete", "create"])
@pytest.mark.parametrize("repair", [False, True])
def test_verification_waits_for_every_source_write(catalogue, source, repair):
    factory, a, b, _, song = catalogue
    pk = song.pk
    if source == "child_insert":
        song.delete(keep_parents=True)
        verify_catalogue_counts(repair=True)

    def first():
        if source == "child_insert":
            with connection.cursor() as cursor:
                cursor.execute("INSERT INTO grow_song (track_id, is_manually_edited) VALUES (%s, false)", [pk])
        elif source == "child_delete":
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM grow_song WHERE track_id = %s", [pk])
        elif source == "move":
            move_song_genre(song, b)
        elif source == "delete":
            Song.objects.get(pk=pk).delete()
        else:
            factory.create_song("New", genre=a)

    def second():
        reports = verify_catalogue_counts(repair=repair)
        assert reports["catalogue"].valid

    race(first, second)
    assert verify_catalogue_counts()["catalogue"].valid


def test_verification_rejects_repeatable_read(catalogue):
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValueError, match="READ COMMITTED"):
            verify_catalogue_counts()


@pytest.mark.parametrize("rollback_move", [False, True])
def test_genre_delete_waits_for_song_assignment_then_is_refused(catalogue, rollback_move):
    _, a, b, _, song = catalogue

    def move():
        move_song_genre(song, b)
        transaction.set_rollback(rollback_move)

    def delete_genre():
        # A graph-bound genre is permanent (0132): the delete still waits for the move, then is refused.
        with pytest.raises(AppValidationException, match="bound to the reference graph"), transaction.atomic():
            Genre.objects.delete_instance(a)

    race(move, delete_genre)
    assert all(report.valid for report in verify_catalogue_counts().values())
    assert Genre.objects.filter(pk=a.pk).exists()
    song.refresh_from_db()
    assert song.membership_genre_id == (a.pk if rollback_move else b.pk)


@pytest.mark.parametrize("edit_kind", ["genre_move", "unchanged_video_lock"])
def test_import_snapshot_excludes_concurrent_admin_edit(catalogue, edit_kind):
    _, _a, b, c, song = catalogue
    run, params = reviewed_import(catalogue, BulkImportRun.Mode.DELTA, b)
    snapshot, release, started, finished = Event(), Event(), Event(), Event()
    original = song_merge.run_steps

    def pause_after_snapshot(cursor, steps, *args, **kwargs):
        result = original(cursor, steps, *args, **kwargs)
        if steps[0][0] == "song_import":
            snapshot.set()
            if not release.wait(5):
                raise TimeoutError("Import test did not release snapshot")
        return result

    def edit():
        started.set()
        if edit_kind == "genre_move":
            move_song_genre(song, c)
        else:
            SongCurationManager().update_youtube(Song.objects.get(pk=song.pk), {}, actor=None)
        finished.set()

    with (
        patch.object(song_merge, "run_steps", side_effect=pause_after_snapshot),
        patch("grow.model.song.SongCurationManager.upsert_admin_rule"),
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        importer = pool.submit(in_connection, lambda: song_merge._merge(run.pk, params, False))
        try:
            assert snapshot.wait(5)
            editor = pool.submit(in_connection, edit)
            assert started.wait(5)
            assert not finished.wait(0.1), "Admin edit bypassed the import source gate"
        finally:
            release.set()
        importer.result(timeout=10)
        editor.result(timeout=10)
    assert all(report.valid for report in verify_catalogue_counts().values())
    assert stored_membership_bucket_counts() == membership_bucket_counts()
    song.refresh_from_db()
    if edit_kind == "genre_move":
        assert song.membership_genre_id == c.pk
    else:
        assert song.membership_genre_id == b.pk  # the import committed first
        assert song.is_manually_edited


@pytest.mark.parametrize("mode", [BulkImportRun.Mode.FULL, BulkImportRun.Mode.DELTA])
@pytest.mark.parametrize("repair", [False, True])
def test_verification_waits_for_running_import(catalogue, mode, repair):
    _, _, b, _, song = catalogue
    run, params = reviewed_import(catalogue, mode, b)

    def second():
        assert verify_catalogue_counts(repair=repair)["catalogue"].valid

    race(lambda: song_merge._merge(run.pk, params, False), second)
    assert all(report.valid for report in verify_catalogue_counts().values())
    song.refresh_from_db()
    assert song.title == "Imported"


def test_savepoint_failure_preserves_outer_projection(catalogue):
    _, a, b, c, song = catalogue

    def failed_mutation():
        with transaction.atomic():
            move_song_genre(song, c)
            raise ValueError("abort inner mutation")

    with transaction.atomic():
        move_song_genre(song, b)
        with pytest.raises(ValueError, match="abort inner mutation"):
            failed_mutation()
        assert catalogue_bucket_counts() == {b.pk: 1}
        assert all(report.valid for report in verify_catalogue_counts().values())
        # The instance still holds the rolled-back genre; manager refresh must handle it.
        move_song_genre(song, a)
    assert all(report.valid for report in verify_catalogue_counts().values())


@pytest.mark.parametrize("table", ["grow_song", "the_music_tree_genre_kit_track"])
def test_truncate_rebuilds_shadow_and_rollback_restores_it(catalogue, table):
    before = catalogue_bucket_counts()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"TRUNCATE {connection.ops.quote_name(table)} CASCADE")
        assert catalogue_bucket_counts() == {}
        assert stored_catalogue_bucket_counts() == {}
        transaction.set_rollback(True)
    assert catalogue_bucket_counts() == before
    assert stored_catalogue_bucket_counts() == before


def test_unrelated_updates_do_not_rewrite_catalogue(catalogue):
    _, _, _, _, song = catalogue

    def stored_versions():
        with connection.cursor() as cursor:
            cursor.execute("SELECT genre_id, tracks_count, xmin::text FROM grow_genre_catalogue_count ORDER BY id")
            return cursor.fetchall()

    versions = stored_versions()
    Track.objects.filter(pk=song.pk).update(title="Renamed")
    Song.objects.filter(pk=song.pk).update(is_manually_edited=True)
    assert stored_versions() == versions
    assert all(report.valid for report in verify_catalogue_counts().values())


@pytest.mark.parametrize("warm", [False, True])
def test_summary_is_coherent_when_writer_commits_before_materialization(catalogue, warm):
    _, a, b, _, song = catalogue
    playlist = GenrePlaylist.objects.get(criteria=a)
    clear_summary_inputs_cache()
    if warm:
        genre_playlist_summaries([playlist.pk])
    committed = []

    def commit_after_statement(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if "UNION ALL" in sql and not committed:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(in_connection, lambda: move_song_genre(song, b)).result(timeout=10)
            committed.append(True)
        return result

    with connection.execute_wrapper(commit_after_statement):
        summary = genre_playlist_summaries([playlist.pk])[playlist.pk]
    assert committed == [True]
    assert summary["catalogue"]["genre_only_tracks_count"] == 1
    assert summary["tracks_count"] == 1
    current = genre_playlist_summaries([playlist.pk])[playlist.pk]
    assert current["catalogue"]["genre_only_tracks_count"] == 0
    assert current["tracks_count"] == 0


@pytest.mark.parametrize("warm", [False, True])
def test_summary_cache_discards_rolled_back_inputs(catalogue, warm):
    _, a, b, _, song = catalogue
    playlist = GenrePlaylist.objects.get(criteria=a)
    clear_summary_inputs_cache()
    if warm:
        genre_playlist_summaries([playlist.pk])
    with transaction.atomic():
        move_song_genre(song, b)
        changed = genre_playlist_summaries([playlist.pk])[playlist.pk]
        assert changed["catalogue"]["genre_only_tracks_count"] == 0
        assert changed["tracks_count"] == 0
        transaction.set_rollback(True)
    restored = genre_playlist_summaries([playlist.pk])[playlist.pk]
    assert restored["catalogue"]["genre_only_tracks_count"] == 1
    assert restored["tracks_count"] == 1


@pytest.mark.parametrize("warm", [False, True])
def test_summary_inputs_use_one_query(catalogue, warm, django_assert_num_queries):
    _, a, _, _, _ = catalogue
    playlist = GenrePlaylist.objects.get(criteria=a)
    clear_summary_inputs_cache()
    genre_selections()  # the closures are cached per tree version, outside the summary's statement
    if warm:
        genre_playlist_summaries([playlist.pk])
    with django_assert_num_queries(1):
        genre_playlist_summaries([playlist.pk])


def legacy_move(song, genre):
    """A writer of 0115's era: it also wrote the `Track.genre_id` column that 0115 counts."""
    move_song_genre(song, genre)
    Track.objects.filter(pk=song.pk).update(genre_id=genre.pk)


@pytest.fixture
def uninstalled_catalogue_projection(catalogue):
    _, a, _, _, song = catalogue
    # 0115 and the 0108 counts its reversal restores read the retired `Track.genre_id`: mirror the effective genre
    # into it, as it was when 0115 ran. Written while the semantic projections are installed, which ignore it.
    Track.objects.filter(pk=song.pk).update(genre_id=a.pk)
    later = [import_module(name) for name in LATER_PROJECTION_MIGRATIONS]
    with transaction.atomic():
        for step in later:
            step.backwards(apps, connection.schema_editor())
    migration = import_module(MIGRATION_0115)
    migration.drop(apps, connection.schema_editor())
    GenreCatalogueCount.objects.all().delete()
    try:
        yield migration
    finally:
        # Failed migration transactions must leave no partial functions or triggers.
        # Reinstalling also restores the schema for the next transaction test.
        migration.drop(apps, connection.schema_editor())
        GenreCatalogueCount.objects.all().delete()
        with transaction.atomic():
            migration.create(apps, connection.schema_editor())
            for step in reversed(later):
                step.forwards(apps, connection.schema_editor())


def test_migration_busy_old_writer_fails_cleanly(catalogue, uninstalled_catalogue_projection):
    _, _, b, _, song = catalogue
    held, release = Event(), Event()

    def old_writer():
        legacy_move(song, b)
        held.set()
        if not release.wait(5):
            raise TimeoutError("Migration test did not release old writer")

    with ThreadPoolExecutor(max_workers=1) as pool:
        writer = pool.submit(in_connection, old_writer)
        try:
            assert held.wait(5)
            with pytest.raises(OperationalError, match=WRITER_RELATION_LOCK_ERROR), transaction.atomic():
                uninstalled_catalogue_projection.create(apps, connection.schema_editor())
        finally:
            release.set()
        writer.result(timeout=10)
    assert not GenreCatalogueCount.objects.exists()
    with transaction.atomic():
        uninstalled_catalogue_projection.create(apps, connection.schema_editor())
    assert all(report.valid for report in verify_catalogue_counts().values())


def test_migration_excludes_new_writer_until_backfill_commits(catalogue, uninstalled_catalogue_projection):
    _, _, b, _, song = catalogue

    def migrate():
        uninstalled_catalogue_projection.create(apps, connection.schema_editor())

    def new_writer():
        legacy_move(song, b)

    race(migrate, new_writer)
    assert all(report.valid for report in verify_catalogue_counts().values())


def test_migration_busy_gate_fails_without_holding_relation_locks(catalogue, uninstalled_catalogue_projection):
    held, release = Event(), Event()

    def gate_holder():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(716731928417)")
        held.set()
        if not release.wait(5):
            raise TimeoutError("Migration test did not release gate")

    with ThreadPoolExecutor(max_workers=1) as pool:
        writer = pool.submit(in_connection, gate_holder)
        try:
            assert held.wait(5)
            with pytest.raises(ProgrammingError, match="source gate is busy"), transaction.atomic():
                uninstalled_catalogue_projection.create(apps, connection.schema_editor())
        finally:
            release.set()
        writer.result(timeout=10)
    assert not GenreCatalogueCount.objects.exists()


def test_migration_rejects_writer_queued_at_old_source_gate(catalogue, uninstalled_catalogue_projection):
    _, _, _, _, song = catalogue
    held, release, started = Event(), Event(), Event()
    writer_pid = []

    def gate_holder():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(716731928417)")
        held.set()
        if not release.wait(5):
            raise TimeoutError("Migration test did not release gate")

    def queued_writer():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            writer_pid.append(cursor.fetchone()[0])
        started.set()
        # Raw writers reach the gate through the rel table's statement-level BEFORE DELETE trigger,
        # after PostgreSQL has already acquired a relation lock.
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM the_music_tree_genre_kit_track_playlist_rel WHERE track_id = %s", [song.pk])

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(in_connection, gate_holder)
        try:
            assert held.wait(5)
            writer = pool.submit(in_connection, queued_writer)
            assert started.wait(5)
            deadline = monotonic() + 3
            while True:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT wait_event FROM pg_stat_activity WHERE pid = %s", writer_pid)
                    row = cursor.fetchone()
                    if row is None:
                        writer.result(timeout=1)  # surface the writer's own failure
                        raise AssertionError("Old writer finished before queuing at the source gate")
                    if row[0] == "advisory":
                        break
                if monotonic() >= deadline:
                    raise TimeoutError("Old writer did not queue at source gate")
                release.wait(0.01)
            with pytest.raises(OperationalError, match=WRITER_RELATION_LOCK_ERROR), transaction.atomic():
                uninstalled_catalogue_projection.create(apps, connection.schema_editor())
        finally:
            release.set()
        holder.result(timeout=10)
        writer.result(timeout=10)
    assert not GenreCatalogueCount.objects.exists()
