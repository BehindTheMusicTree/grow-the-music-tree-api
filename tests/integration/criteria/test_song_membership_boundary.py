from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import import_module
from threading import Barrier, Event
from uuid import uuid4

import pytest
from django.apps import apps
from django.db import IntegrityError, connection, connections, transaction
from the_music_tree_genre_kit.criteria.track_playlist_rel.TrackPlaylistRel import TrackPlaylistRel
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.genre_graph.models import (
    GenreGraphAssignmentState,
    GenreGraphAttribution,
    GenreGraphDataset,
)
from the_music_tree_genre_kit.genre_graph.storage import graph_read_snapshot
from the_music_tree_genre_kit.track.Track import Track

from grow.genre_graph.service import write_song_attributions
from grow.genre_music.catalogue_verification import catalogue_bucket_counts
from grow.genre_music.membership import exact_membership_counts, membership_bucket_counts
from grow.genre_selection_counts import sql_v1 as selection_counts
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.playlist.children.criteria.CriteriaPlaylist import CriteriaPlaylist
from grow.model.playlist.children.criteria.genre.GenrePlaylist import GenrePlaylist
from grow.model.song.Song import Song
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_song_graph, move_song_genre

pytestmark = pytest.mark.django_db


def test_semantic_membership_ignores_legacy_genre_and_display_parent():
    factory = ModelFixtureFactory(None)
    display = factory.create_genre("Display")
    semantic = factory.create_genre("Semantic")
    song = factory.create_song("Song", display)
    Track.objects.filter(pk=song.pk).update(genre=display)  # The legacy column, which membership must ignore.
    empty = factory.create_song("Unassigned", display)
    install_song_graph({display: [], semantic: [song]})
    assert dict(Song.objects.values_list("track_id", "membership_genre_id")) == {
        song.pk: semantic.pk,
        empty.pk: None,
    }
    selected = Song.objects.filter(membership_genre=semantic).select_related("membership_genre")
    assert selected.get().membership_genre == semantic
    assert catalogue_bucket_counts() == {semantic.pk: 1, None: 1}
    song.refresh_from_db()
    assert song.genre_id == display.pk


def test_assignment_evidence_does_not_duplicate_membership_and_clear_never_falls_back():
    factory = ModelFixtureFactory(None)
    genre = factory.create_genre("Direct")
    song = factory.create_song("Song", genre)
    dataset = install_song_graph({genre: []})
    dataset = write_song_attributions(
        song_id=song.pk,
        attributions={
            genre.genre_graph_id or f"LOCAL:{genre.pk}": [
                {"decisionId": key, "source": "fixture", "rationale": "Independent decision"} for key in ("one", "two")
            ]
        },
        expected_revision=dataset.revision,
        expected_membership_revision=dataset.membership_revision,
        expected_assignment_revision=None,
    )
    assert list(Song.objects.values_list("track_id", "membership_genre_id")) == [(song.pk, genre.pk)]
    write_song_attributions(
        song_id=song.pk,
        attributions={},
        expected_revision=dataset.revision,
        expected_membership_revision=dataset.membership_revision,
        expected_assignment_revision=GenreGraphAssignmentState.objects.get(dataset=dataset, track_id=song.pk).revision,
    )
    assert Song.objects.get(pk=song.pk).membership_genre_id is None


def test_membership_verification_uses_semantic_genre_for_existing_playlist_relations():
    factory = ModelFixtureFactory(None)
    display = factory.create_genre("Display")
    semantic = factory.create_genre("Semantic")
    song = factory.create_song("Song", display)
    install_song_graph({display: [], semantic: [song]})
    display_playlist = GenrePlaylist.objects.get(criteria=display)
    semantic_playlist = GenrePlaylist.objects.get(criteria=semantic)
    TrackPlaylistRel.objects.get_or_create(playlist=semantic_playlist, track=song, defaults={"user": None})
    # A stale relation left in the display playlist: verification must count it under the semantic genre.
    TrackPlaylistRel.objects.get_or_create(playlist=display_playlist, track=song, defaults={"user": None})

    buckets = membership_bucket_counts()
    assert buckets[(display_playlist.pk, semantic.pk)] == 1
    assert buckets[(semantic_playlist.pk, semantic.pk)] == 1
    exact = exact_membership_counts()
    assert exact.get(display_playlist.pk, 0) == 0
    assert exact[semantic_playlist.pk] == 1


def test_kit_unique_constraint_rejects_a_second_node_for_a_track_in_the_dataset():
    factory = ModelFixtureFactory(None)
    first = factory.create_genre("First")
    second = factory.create_genre("Second")
    song = factory.create_song("Song", None)
    other = factory.create_song("Other", None)
    dataset = install_song_graph({first: [song], second: [other]})
    nodes = list(dataset.nodes.order_by("identity"))
    first_node = dataset.nodes.get(identity=f"LOCAL:{first.pk}")
    second_node = next(node for node in nodes if node.pk != first_node.pk)
    with pytest.raises(IntegrityError), transaction.atomic():
        GenreGraphAttribution.objects.create(track_id=song.pk, node=second_node, dataset_id="grow")
    with pytest.raises(IntegrityError), transaction.atomic():
        GenreGraphAttribution.objects.filter(track_id=other.pk).update(track_id=song.pk)
    assert GenreGraphAttribution.objects.filter(track_id=song.pk).count() == 1


def test_other_datasets_keep_their_own_attribution_for_a_track():
    factory = ModelFixtureFactory(None)
    song = factory.create_song("Song", None)
    for key in ("personal-one", "personal-two"):
        dataset = GenreGraphDataset.objects.create(
            key=key, contract_version=8, curation_exported_on=datetime(2026, 1, 1, tzinfo=UTC)
        )
        node = dataset.nodes.create(identity="one", is_umbrella=False, is_overview=False)
        GenreGraphAttribution.objects.create(track_id=song.pk, node=node, dataset=dataset)
    assert GenreGraphAttribution.objects.filter(track_id=song.pk).count() == 2
    assert Song.objects.get(pk=song.pk).membership_genre_id is None


@pytest.mark.parametrize("field", ["dataset_id", "identity"])
def test_assigned_node_identity_cannot_change_across_membership_boundary(field):
    factory = ModelFixtureFactory(None)
    genre = factory.create_genre("Direct")
    song = factory.create_song("Song", None)
    dataset = install_song_graph({genre: [song]})
    node = dataset.nodes.get(identity=f"LOCAL:{genre.pk}")
    other = GenreGraphDataset.objects.create(
        key="other", contract_version=8, curation_exported_on=datetime(2026, 1, 1, tzinfo=UTC)
    )
    value = other.pk if field == "dataset_id" else "LOCAL:changed"
    with pytest.raises(IntegrityError), transaction.atomic():
        dataset.nodes.filter(pk=node.pk).update(**{field: value})
    assert Song.objects.get(pk=song.pk).membership_genre_id == genre.pk


def test_membership_observes_activation_rollback_without_process_state():
    factory = ModelFixtureFactory(None)
    genre = factory.create_genre("Direct")
    song = factory.create_song("Song", genre)
    install_song_graph({genre: [song]})

    def clear_and_abort():
        with transaction.atomic():
            # install_song_graph only writes the attributions it is given, so the clear goes through the writer.
            move_song_genre(song, None)
            assert Song.objects.get(pk=song.pk).membership_genre_id is None
            raise RuntimeError("rollback")

    with pytest.raises(RuntimeError, match="rollback"):
        clear_and_abort()
    assert Song.objects.get(pk=song.pk).membership_genre_id == genre.pk


def test_retired_assignment_never_reuses_legacy_genre():
    factory = ModelFixtureFactory(None)
    legacy = factory.create_genre("Legacy")
    semantic = factory.create_genre("Semantic")
    song = factory.create_song("Song", legacy)
    Track.objects.filter(pk=song.pk).update(genre=legacy)
    dataset = install_song_graph({legacy: [], semantic: [song]})
    GenreGraphAttribution.objects.filter(track_id=song.pk).delete()
    dataset.nodes.filter(identity=f"LOCAL:{semantic.pk}").update(is_active=False)
    assert Song.objects.get(pk=song.pk).membership_genre_id is None
    assert Song.objects.get(pk=song.pk).genre_id == legacy.pk


@contextmanager
def count_song_updates():
    """Count UPDATE statements on grow_song, including those that match no row."""
    with connection.cursor() as cursor:
        cursor.execute(
            """CREATE FUNCTION test_count_song_updates() RETURNS trigger AS $$
            BEGIN
                PERFORM set_config('test.song_updates',
                    (COALESCE(NULLIF(current_setting('test.song_updates', true), ''), '0')::int + 1)::text, true);
                RETURN NULL;
            END; $$ LANGUAGE plpgsql"""
        )
        cursor.execute(
            "CREATE TRIGGER test_count_song_updates AFTER UPDATE ON grow_song "
            "FOR EACH STATEMENT EXECUTE FUNCTION test_count_song_updates()"
        )
        cursor.execute("SELECT set_config('test.song_updates', '0', true)")

    def count():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('test.song_updates')::int")
            return cursor.fetchone()[0]

    yield count  # the test transaction rolls the trigger back


@pytest.mark.skipif(connection.vendor != "postgresql", reason="Statement triggers are PostgreSQL only")
def test_non_membership_node_update_skips_song_refresh():
    factory = ModelFixtureFactory(None)
    genre = factory.create_genre("Direct")
    song = factory.create_song("Song", None)
    dataset = install_song_graph({genre: [song]})
    with count_song_updates() as updates:
        dataset.nodes.update(is_overview=True)
        assert updates() == 0
    assert Song.objects.get(pk=song.pk).membership_genre_id == genre.pk


@pytest.mark.skipif(connection.vendor != "postgresql", reason="Statement triggers are PostgreSQL only")
def test_non_genre_track_update_skips_song_refresh():
    factory = ModelFixtureFactory(None)
    genre = factory.create_genre("Direct")
    song = factory.create_song("Song", None)
    install_song_graph({genre: [song]})
    with count_song_updates() as updates, connection.cursor() as cursor:
        cursor.execute("UPDATE the_music_tree_genre_kit_track SET track_number = 1")
        assert updates() == 0


@pytest.mark.skipif(connection.vendor != "postgresql", reason="Statement triggers are PostgreSQL only")
def test_scoped_attribution_delete_still_refreshes_songs():
    factory = ModelFixtureFactory(None)
    genre = factory.create_genre("Direct")
    song = factory.create_song("Song", None)
    install_song_graph({genre: [song]})
    with count_song_updates() as updates:
        GenreGraphAttribution.objects.filter(track_id=song.pk).delete()
        assert updates() >= 1
    assert Song.objects.get(pk=song.pk).membership_genre_id is None


@pytest.mark.skipif(connection.vendor != "postgresql", reason="Statement triggers are PostgreSQL only")
def test_song_genre_trigger_migration_reverses_to_the_boundary_bodies():
    migration = import_module("grow.migrations.0191_song_genre_trigger_empty_scope")
    name = "grow_song_genre_genregraphnode_update"

    def definition():
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT pg_get_functiondef('{name}'::regproc)")
            return cursor.fetchone()[0]

    fixed = definition()
    assert "IF NOT EXISTS" in fixed
    editor = connection.schema_editor()
    migration.backward(apps, editor)
    legacy = definition()
    assert "IF NOT EXISTS" not in legacy
    boundary = import_module("grow.migrations.0140_song_membership_boundary")
    with connection.cursor() as cursor:
        cursor.execute(f"DROP FUNCTION {name}() CASCADE")
        for statement in boundary.postgres_statements():
            if f"CREATE FUNCTION {name}()" in statement:
                cursor.execute(statement)
    assert definition() == legacy
    migration.forward(apps, editor)
    assert definition() == fixed


def test_boundary_reversal_and_reinstallation_preserve_sources():
    factory = ModelFixtureFactory(None)
    legacy = factory.create_genre("Legacy")
    semantic = factory.create_genre("Semantic")
    song = factory.create_song("Song", legacy)
    Track.objects.filter(pk=song.pk).update(genre=legacy)
    install_song_graph({legacy: [], semantic: [song]})
    migration = import_module("grow.migrations.0140_song_membership_boundary")
    editor = connection.schema_editor()
    before = list(GenreGraphAttribution.objects.values_list("pk", "track_id", "node_id"))
    catalogue = import_module("grow.migrations.0141_semantic_catalogue_projection")
    playlists = import_module("grow.migrations.0142_semantic_playlist_projection")
    evidence = import_module("grow.migrations.0159_gate_graph_evidence_links")
    for statement in selection_counts.uninstall():
        editor.execute(statement)
    evidence.uninstall(apps, editor)
    playlists.backwards(apps, editor)
    catalogue.backwards(apps, editor)
    migration.drop_boundary(apps, editor)
    assert list(GenreGraphAttribution.objects.values_list("pk", "track_id", "node_id")) == before
    assert Song.objects.get(pk=song.pk).genre_id == legacy.pk
    migration.create_boundary(apps, editor)
    catalogue.forwards(apps, editor)
    playlists.forwards(apps, editor)
    evidence.install(apps, editor)
    for statement in selection_counts.install():
        editor.execute(statement)
    assert Song.objects.get(pk=song.pk).membership_genre_id == semantic.pk


@pytest.mark.skipif(connection.vendor != "postgresql", reason="Statement triggers are PostgreSQL only")
def test_drop_legacy_song_genre_reverses_and_reapplies_the_boundary_triggers():
    migration = import_module("grow.migrations.0199_drop_legacy_song_genre")
    refresh = import_module("grow.migrations.0191_song_genre_trigger_empty_scope")
    boundary = import_module("grow.migrations.0140_song_membership_boundary")
    refresh_trigger = refresh.function_name(boundary.TRACK, "UPDATE")
    dataset_trigger = "grow_song_genre_dataset_insert"
    editor = connection.schema_editor()

    def effective_definition():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_get_functiondef('grow_effective_genre'::regproc)")
            return cursor.fetchone()[0]

    def trigger_exists(name):
        with connection.cursor() as cursor:
            cursor.execute("SELECT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = %s)", [name])
            return cursor.fetchone()[0]

    fixed = effective_definition()
    assert not trigger_exists(refresh_trigger)
    assert not trigger_exists(dataset_trigger)
    migration.backward(apps, editor)
    assert effective_definition() != fixed
    assert trigger_exists(refresh_trigger)
    assert trigger_exists(dataset_trigger)
    migration.forward(apps, editor)
    assert effective_definition() == fixed
    assert not trigger_exists(refresh_trigger)
    assert not trigger_exists(dataset_trigger)


@pytest.mark.skipif(connection.vendor != "postgresql", reason="Statement triggers are PostgreSQL only")
def test_drop_legacy_song_genre_refuses_legacy_genres_without_a_dataset():
    migration = import_module("grow.migrations.0199_drop_legacy_song_genre")
    factory = ModelFixtureFactory(None)
    genre = factory.create_genre("Legacy")
    song = factory.create_song("Song", None)
    Track.objects.filter(pk=song.pk).update(genre=genre)
    # Legacy-state setup: the materialised membership without a dataset. Only maintenance writes may set it (the
    # guard in migration 0140 refuses it otherwise), so the merge's transaction-local maintenance switch is used.
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('grow.membership_maintenance', 'on', true)")
    Song.objects.filter(pk=song.pk).update(membership_genre=genre)

    with pytest.raises(RuntimeError, match="Import the reference graph"):
        migration.forward(apps, connection.schema_editor())


def test_boundary_ddl_and_assignments_roll_back_together():
    factory = ModelFixtureFactory(None)
    genre = factory.create_genre("Direct")
    song = factory.create_song("Song", genre)
    install_song_graph({genre: [song]})
    migration = import_module("grow.migrations.0140_song_membership_boundary")

    def reverse_and_abort():
        with transaction.atomic():
            for statement in selection_counts.uninstall():
                connection.schema_editor().execute(statement)
            import_module("grow.migrations.0142_semantic_playlist_projection").backwards(
                apps, connection.schema_editor()
            )
            import_module("grow.migrations.0141_semantic_catalogue_projection").backwards(
                apps, connection.schema_editor()
            )
            import_module("grow.migrations.0159_gate_graph_evidence_links").uninstall(apps, connection.schema_editor())
            migration.drop_boundary(apps, connection.schema_editor())
            GenreGraphAttribution.objects.filter(track_id=song.pk).delete()
            raise RuntimeError("abort migration")

    with pytest.raises(RuntimeError, match="abort migration"):
        reverse_and_abort()
    assert Song.objects.get(pk=song.pk).membership_genre_id == genre.pk


@pytest.mark.django_db(transaction=True)
def test_concurrent_raw_assignments_leave_a_single_attribution():
    CriteriaType.objects.get_or_create(pk=0, defaults={"label": "genre"})
    GenreTreeVersion.objects.get_or_create(pk=1, defaults={"token": uuid4(), "closure_token": uuid4()})
    CriteriaPlaylist.objects.get_or_create(user=None, criteria=None, type_id=0)
    factory = ModelFixtureFactory(None)
    song = factory.create_song("Song", None)
    dataset = GenreGraphDataset.objects.create(
        key="grow", contract_version=8, curation_exported_on=datetime(2026, 1, 1, tzinfo=UTC)
    )
    nodes = [dataset.nodes.create(identity=key, is_umbrella=False, is_overview=False).pk for key in ("one", "two")]
    barrier = Barrier(2)

    def assign(node_id):
        try:
            barrier.wait(timeout=10)
            with transaction.atomic():
                with connections["default"].cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '10s'")
                GenreGraphAttribution.objects.create(track_id=song.pk, node_id=node_id, dataset_id="grow")
            return True
        except IntegrityError:
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(assign, nodes))
    assert sorted(results) == [False, True]
    assert GenreGraphAttribution.objects.filter(track_id=song.pk).count() == 1


@pytest.mark.django_db(transaction=True)
def test_membership_and_graph_revision_share_read_snapshot():
    CriteriaType.objects.get_or_create(pk=0, defaults={"label": "genre"})
    GenreTreeVersion.objects.get_or_create(pk=1, defaults={"token": uuid4(), "closure_token": uuid4()})
    CriteriaPlaylist.objects.get_or_create(user=None, criteria=None, type_id=0)
    factory = ModelFixtureFactory(None)
    first = factory.create_genre("First")
    second = factory.create_genre("Second")
    song = factory.create_song("Song", None)
    dataset = install_song_graph({first: [song], second: []})
    dataset.refresh_from_db()
    initial_revision = dataset.membership_revision
    ready, committed = Event(), Event()

    def reassign():
        try:
            if not ready.wait(timeout=10):
                raise RuntimeError("Reader did not establish its snapshot")
            write_song_attributions(
                song_id=song.pk,
                attributions={f"LOCAL:{second.pk}": [{"decisionId": "new", "source": "test", "rationale": "Move"}]},
                expected_revision=dataset.revision,
                expected_membership_revision=initial_revision,
                expected_assignment_revision=GenreGraphAssignmentState.objects.get(
                    dataset=dataset, track_id=song.pk
                ).revision,
            )
            committed.set()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        writer = pool.submit(reassign)
        with graph_read_snapshot():
            assert Song.objects.get(pk=song.pk).membership_genre_id == first.pk
            ready.set()
            if not committed.wait(timeout=10):
                writer.result(timeout=1)
                pytest.fail("Writer did not commit while reader held a snapshot")
            assert GenreGraphDataset.objects.get(pk=dataset.pk).membership_revision == initial_revision
            assert Song.objects.get(pk=song.pk).membership_genre_id == first.pk
        writer.result(timeout=10)
    assert Song.objects.get(pk=song.pk).membership_genre_id == second.pk
    assert GenreGraphDataset.objects.get(pk=dataset.pk).membership_revision != initial_revision
