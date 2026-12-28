import os
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from django.conf import settings
from django.db import connection, transaction
from testcontainers.community.postgres import PostgresContainer
from the_music_tree_genre_kit.genre_graph import storage

from grow.genre_graph import snapshot
from tests.utils.pre_retirement_db import build_template, clone_of
from tests.utils.restore_kit_seeded_data import restore_kit_seeded_data, snapshot_kit_seeded_data
from tests.utils.song_graph import reset_declared_parents, reset_song_genres


@pytest.fixture(scope="session")
def postgres_container():
    """One PostgreSQL 16 server per test session, like prod, staging and perf."""
    # The database is thrown away with the session, so nothing needs to survive a crash.
    durability_off = "postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off"
    with PostgresContainer("postgres:16-alpine", driver=None).with_command(durability_off) as container:
        yield container


@pytest.fixture(scope="session")
def django_db_modify_db_settings(postgres_container, django_db_modify_db_settings_xdist_suffix):
    """Point the fixed `DATABASES` of tests.settings at the session container before Django creates the test database."""
    default = settings.DATABASES["default"]
    default.update(
        HOST=postgres_container.get_container_host_ip(),
        PORT=str(postgres_container.get_exposed_port(5432)),
        USER=postgres_container.username,
        PASSWORD=postgres_container.password,
    )
    # Tests that start a child interpreter or a scratch database rebuild their connection from this URL.
    os.environ["POSTGRES_TEST_DATABASE_URL"] = (
        f"postgres://{default['USER']}:{default['PASSWORD']}@{default['HOST']}:{default['PORT']}/{default['NAME']}"
    )


@pytest.fixture(scope="session")
def migration_seed_snapshot(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        return snapshot_kit_seeded_data()


@pytest.fixture(scope="session")
def pre_retirement_template(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        return build_template()


@pytest.fixture
def pre_retirement_db(pre_retirement_template, django_db_blocker):
    """Run the test in a fresh database stopped before the irreversible playlist retirement."""
    with django_db_blocker.unblock(), clone_of(pre_retirement_template):
        yield


@pytest.fixture(autouse=True)
def reset_declared_graph_parents():
    """Graph parents declared by a test are published by its next install only."""
    yield
    reset_declared_parents()
    reset_song_genres()


@pytest.fixture(autouse=True)
def restore_flushed_migration_seeds(request):
    """A transactional test flushes every table on teardown, migration seeds included: restore them first."""
    django_test_case = request.instance is not None and hasattr(request.instance, "_fixture_setup")
    marker = request.node.get_closest_marker("django_db")
    uses_db = django_test_case or marker is not None or {"db", "transactional_db"} & set(request.fixturenames)
    if not uses_db:
        return
    # Snapshot at the first database test, before any flush can have emptied the seeds.
    snapshot = request.getfixturevalue("migration_seed_snapshot")
    if django_test_case:
        return  # Django TestCase classes manage their own database state in setUp.
    transactional = "transactional_db" in request.fixturenames or (
        marker is not None and marker.kwargs.get("transaction", False)
    )
    if not transactional:
        return
    request.getfixturevalue("_django_db_helper")
    restore_kit_seeded_data(snapshot)


@pytest.fixture(autouse=True)
def graph_read_snapshot_in_test_case(monkeypatch):
    """`graph_read_snapshot` refuses to start inside an atomic block, and a Django `TestCase` wraps every test in two.

    Only those test blocks count as outside: the snapshot then runs in a savepoint, without REPEATABLE READ, which
    cannot be set after the test's first query. An atomic block opened by the code under test is still refused, and
    transactional tests (query budgets, concurrency) keep the real protocol."""
    kit_snapshot = storage.graph_read_snapshot

    @contextmanager
    def graph_read_snapshot():
        blocks = connection.atomic_blocks
        if getattr(connection, "graph_snapshot_depth", 0) or not blocks or not all(b._from_testcase for b in blocks):
            with kit_snapshot():
                yield
            return
        with transaction.atomic():
            connection.graph_snapshot_depth = 1
            try:
                yield
            finally:
                connection.graph_snapshot_depth = 0

    monkeypatch.setattr(storage, "graph_read_snapshot", graph_read_snapshot)
    monkeypatch.setattr(snapshot, "graph_read_snapshot", graph_read_snapshot)


@pytest.fixture(autouse=True)
def django_q_cluster_alive():
    """Privileged status reads ask Redis for live django-q clusters; tests report one alive unless they override it."""
    with patch("grow.bulk_import.status.Stat.get_all", return_value=[object()]) as get_all:
        yield get_all
