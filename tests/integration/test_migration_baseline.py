"""The two baseline migrations on scratch databases: empty, complete, partial and interrupted histories (#1010)."""

import os
import subprocess
import sys
import uuid
from importlib import import_module
from pathlib import Path

import psycopg
import pytest
from django.db import connection
from psycopg import sql

from grow.management.commands.migrate import INCOMPLETE_HISTORY_ERROR
from tests.utils.schema_snapshot import snapshot

ROOT = Path(__file__).resolve().parents[2]
CORE = "0001_baseline_core"
CATALOGUE = "0002_baseline_catalogue"


def _replaced(name):
    return [migration for _, migration in import_module(f"grow.migrations.{name}").Migration.replaces]


@pytest.fixture
def database_url(django_db_modify_db_settings):
    server = os.environ["POSTGRES_TEST_DATABASE_URL"].rsplit("/", 1)[0]
    name = f"baseline_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(f"{server}/postgres", autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield f"{server}/{name}"
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def _migrate(url, *arguments):
    return subprocess.run(
        [sys.executable, "-m", "django", "migrate", "--no-input", *arguments],
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT),
            "DJANGO_SETTINGS_MODULE": "tests.child_settings",
            "POSTGRES_TEST_DATABASE_URL": url,
        },
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )


def _query(url, statement, params=None):
    with psycopg.connect(url, autocommit=True) as connection:
        return connection.execute(statement, params).fetchall()


def _execute(url, statement, params=None):
    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute(statement, params)


def _schema(url):
    with psycopg.connect(url, autocommit=True) as connection:
        return snapshot(connection)


def _grow_history(url):
    return {name for (name,) in _query(url, "SELECT name FROM django_migrations WHERE app = 'grow'")}


def _seeded_rows(url):
    tables = (
        "auth_user",
        "grow_user_profile",
        "the_music_tree_genre_kit_criteriatype",
        "the_music_tree_genre_kit_playlist",
        "grow_criteria_playlist",
        "grow_genre_tree_version",
        "grow_reference_ownership",
        "grow_reference_state",
        "grow_curation_entry",
        "grow_genre_edge_rule",
    )
    return {table: sorted(_query(url, f"SELECT to_jsonb(t)::text FROM {table} t")) for table in tables}


def test_empty_database_gets_the_seeded_catalogue_and_a_complete_history_is_left_alone(database_url):
    result = _migrate(database_url)
    assert result.returncode == 0, result.stdout + result.stderr

    assert _query(database_url, "SELECT id, label FROM the_music_tree_genre_kit_criteriatype ORDER BY id") == [
        (0, "genre"),
        (1, "tag"),
    ]
    assert _query(
        database_url,
        "SELECT c.type_id FROM grow_criteria_playlist c JOIN the_music_tree_genre_kit_playlist p "
        "ON p.uuid = c.playlist_id WHERE c.criteria_id IS NULL AND p.user_id IS NULL ORDER BY c.type_id",
    ) == [(0,), (1,)]
    assert _query(database_url, "SELECT domain, owner FROM grow_reference_ownership ORDER BY domain") == [
        ("genres", "pipeline"),
        ("places", "pipeline"),
        ("tags", "pipeline"),
    ]
    assert _query(database_url, "SELECT id FROM grow_reference_state") == [(1,)]
    assert _query(database_url, "SELECT id FROM grow_genre_tree_version") == [(1,)]
    assert _query(database_url, "SELECT count(*) FROM grow_curation_entry") == [(751,)]
    assert _query(database_url, "SELECT count(*) FROM grow_genre_edge_rule WHERE decision_id = uuid::text") == [(1077,)]
    assert _query(database_url, "SELECT id, username FROM auth_user") == [(3, "curation-bot")]
    assert _query(database_url, "SELECT nextval('auth_user_id_seq'), nextval('grow_user_profile_id_seq')") == [(4, 2)]

    # Without this cost the planner scans every genre instead of using the trigram index.
    assert _query(
        database_url,
        "SELECT proname, procost FROM pg_proc "
        "WHERE proname IN ('word_similarity_op', 'word_similarity_commutator_op') ORDER BY proname",
    ) == [("word_similarity_commutator_op", 1000), ("word_similarity_op", 1000)]

    replaced = {*_replaced(CORE), *_replaced(CATALOGUE)}
    history = replaced | {path.stem for path in (ROOT / "grow" / "migrations").glob("0*.py")}
    assert _grow_history(database_url) == history

    # A database migrated by the previous version records the replaced names only.
    _execute(database_url, "DELETE FROM django_migrations WHERE app = 'grow' AND name IN (%s, %s)", [CORE, CATALOGUE])
    _execute(database_url, "UPDATE grow_curation_entry SET reason = 'sentinel' WHERE key = 'LOCAL:reggae-dub'")
    schema, rows = _schema(database_url), _seeded_rows(database_url)

    for _ in range(2):
        result = _migrate(database_url)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "No migrations to apply." in result.stdout
        assert (_schema(database_url), _seeded_rows(database_url)) == (schema, rows)
    assert _grow_history(database_url) == history


@pytest.mark.parametrize("names", [["0001_initial"], _replaced(CORE), _replaced(CATALOGUE)])
def test_partial_history_is_refused_before_any_change(database_url, names):
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "CREATE TABLE django_migrations (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, "
            "app varchar(255) NOT NULL, name varchar(255) NOT NULL, applied timestamptz NOT NULL)"
        )
        connection.cursor().executemany(
            "INSERT INTO django_migrations (app, name, applied) VALUES ('grow', %s, now())",
            [[name] for name in names],
        )
    schema = _schema(database_url)

    result = _migrate(database_url)

    assert result.returncode != 0
    assert INCOMPLETE_HISTORY_ERROR in result.stderr
    assert _schema(database_url) == schema


def test_baselines_cannot_be_reversed(database_url):
    result = _migrate(database_url)
    assert result.returncode == 0, result.stdout + result.stderr
    schema = _schema(database_url)

    result = _migrate(database_url, "grow", CORE)

    assert result.returncode != 0
    assert "IrreversibleError" in result.stderr
    assert CATALOGUE in _grow_history(database_url)
    # Migrations added after the baseline may reverse first: the baseline tables must all survive.
    assert set(_schema(database_url)["tables"]) == set(schema["tables"])


@pytest.mark.django_db
def test_essential_songs_have_one_unique_constraint_per_column_set():
    with connection.cursor() as cursor:
        constraints = connection.introspection.get_constraints(cursor, "grow_genre_essential_songs")

    uniques = [tuple(c["columns"]) for c in constraints.values() if c["unique"] and not c["primary_key"]]

    assert sorted(uniques) == [("genre_id", "position"), ("genre_id", "song_id")]


def test_installation_interrupted_between_the_baselines_is_refused(database_url):
    result = _migrate(database_url, "grow", CORE)
    assert result.returncode == 0, result.stdout + result.stderr
    schema = _schema(database_url)

    result = _migrate(database_url)

    assert result.returncode != 0
    assert INCOMPLETE_HISTORY_ERROR in result.stderr
    assert _schema(database_url) == schema
