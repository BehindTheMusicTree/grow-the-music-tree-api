"""A database stopped before the irreversible playlist retirement migration (grow 0239), for tests that rewind migrations."""

import os
from contextlib import contextmanager

from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

LAST_REVERSIBLE = [("grow", "0238_genre_view_weights")]


def _targets():
    executor = MigrationExecutor(connection)
    leaves = [
        node for node in executor.loader.graph.leaf_nodes() if node[0] not in ("grow", "the_music_tree_genre_kit")
    ]
    return executor, [*leaves, *LAST_REVERSIBLE, ("the_music_tree_genre_kit", "0034_remove_track_genre")]


@contextmanager
def _database(name: str):
    original = connection.settings_dict["NAME"]
    connection.close()
    connection.settings_dict["NAME"] = name
    ContentType.objects.clear_cache()
    try:
        yield
    finally:
        connection.close()
        connection.settings_dict["NAME"] = original
        ContentType.objects.clear_cache()


def _run_on_maintenance_database(*statements: str) -> None:
    with _database("postgres"), connection.cursor() as cursor:
        for statement in statements:
            cursor.execute(statement)


def discard_genres() -> None:
    """Before remigrating to the leaves: the retirement guard refuses genres whose data predates their playlists."""
    with connection.cursor() as cursor:
        cursor.execute("TRUNCATE grow_criteria CASCADE")


def build_template() -> str:
    """Create the template database once per test session (and per xdist worker)."""
    name = f"pre_retirement_{os.environ.get('PYTEST_XDIST_WORKER', 'main')}"
    _run_on_maintenance_database(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)", f"CREATE DATABASE {name}")
    with _database(name):
        executor, targets = _targets()
        executor.migrate(targets)
    return name


@contextmanager
def clone_of(template: str):
    name = f"{template}_clone"
    _run_on_maintenance_database(
        f"DROP DATABASE IF EXISTS {name} WITH (FORCE)", f"CREATE DATABASE {name} TEMPLATE {template}"
    )
    try:
        with _database(name):
            yield
    finally:
        _run_on_maintenance_database(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
