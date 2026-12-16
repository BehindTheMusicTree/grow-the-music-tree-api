"""Migration 0140 resumed after an interrupted run must end in the state a clean run leaves."""

from contextlib import contextmanager
from importlib import import_module
from uuid import uuid4

import psycopg
import pytest
from django.apps import apps
from django.db import connection, transaction
from psycopg import sql

from grow.genre_selection_counts import sql_v1 as selection_counts
from grow.model.song.Song import Song
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_song_graph

boundary = import_module("grow.migrations.0140_song_membership_boundary")
catalogue = import_module("grow.migrations.0141_semantic_catalogue_projection")
playlists = import_module("grow.migrations.0142_semantic_playlist_projection")
evidence = import_module("grow.migrations.0159_gate_graph_evidence_links")
SONG = boundary.SONG
FK = f"{SONG}_genre_id_fk"
INDEX = f"{SONG}_genre_id_idx"


@contextmanager
def scratch_database():
    """Run against a copy of the test database so the rewound schema never leaks into other tests."""
    settings = connection.settings_dict
    original = settings["NAME"]
    scratch = f"grow_0140_{uuid4().hex}"
    connection_args = {
        k: settings[key] for k, key in (("host", "HOST"), ("port", "PORT"), ("user", "USER"), ("password", "PASSWORD"))
    }
    connection.close()
    with psycopg.connect(dbname="postgres", autocommit=True, **connection_args) as admin:
        admin.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(scratch), sql.Identifier(original))
        )
    settings["NAME"] = scratch
    try:
        yield
    finally:
        connection.close()
        settings["NAME"] = original
        with psycopg.connect(dbname="postgres", autocommit=True, **connection_args) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(scratch)))


def rewind_to_pre_boundary():
    # The dependent reversals take table locks that need a transaction; the boundary itself does not.
    with transaction.atomic():
        editor = connection.schema_editor()
        for statement in selection_counts.uninstall():
            editor.execute(statement)
        evidence.uninstall(apps, editor)
        playlists.backwards(apps, editor)
        catalogue.backwards(apps, editor)
    rewind_boundary()


def rewind_boundary():
    editor = connection.schema_editor()
    boundary.drop_boundary(apps, editor)
    boundary.drop_column(apps, editor)


def interrupt(kind):
    editor = connection.schema_editor()
    if kind == "fk_not_validated":
        editor.execute(f"ALTER TABLE {SONG} ADD COLUMN genre_id uuid NULL")
        editor.execute(
            f"ALTER TABLE {SONG} ADD CONSTRAINT {FK} FOREIGN KEY (genre_id) "
            "REFERENCES grow_genre (criteria_ptr_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED NOT VALID"
        )
    elif kind == "invalid_index":
        boundary.add_column(apps, editor)
        with connection.cursor() as cursor:
            cursor.execute(f"UPDATE pg_index SET indisvalid = false WHERE indexrelid = '{INDEX}'::regclass")
    elif kind == "statements_installed":
        boundary.add_column(apps, editor)
        with transaction.atomic(), connection.cursor() as cursor:
            for statement in boundary.postgres_statements():
                cursor.execute(statement)
    else:
        raise AssertionError(kind)


def resume():
    editor = connection.schema_editor()
    boundary.add_column(apps, editor)
    boundary.create_boundary(apps, editor)


def snapshot():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT data_type, is_nullable FROM information_schema.columns WHERE table_name = %s AND column_name = 'genre_id'",
            [SONG],
        )
        column = cursor.fetchall()
        cursor.execute(
            "SELECT convalidated, pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = %s AND conrelid = %s::regclass",
            [FK, SONG],
        )
        constraint = cursor.fetchall()
        cursor.execute(
            "SELECT i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i WHERE i.indexrelid = %s::regclass",
            [INDEX],
        )
        index = cursor.fetchall()
        cursor.execute(
            "SELECT tgname, tgrelid::regclass::text, pg_get_triggerdef(oid) FROM pg_trigger "
            "WHERE NOT tgisinternal ORDER BY 1, 2"
        )
        triggers = cursor.fetchall()
        cursor.execute("SELECT proname, pg_get_functiondef(oid) FROM pg_proc WHERE proname LIKE 'grow\\_%' ORDER BY 1")
        functions = cursor.fetchall()
        cursor.execute(f"SELECT track_id, genre_id FROM {SONG} ORDER BY track_id")
        genres = cursor.fetchall()
    return column, constraint, index, triggers, functions, genres


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("interruption", ["fk_not_validated", "invalid_index", "statements_installed"])
def test_resumed_0140_matches_a_clean_run(interruption):
    with scratch_database():
        factory = ModelFixtureFactory(None)
        legacy = factory.create_genre("Legacy")
        semantic = factory.create_genre("Semantic")
        song = factory.create_song("Song", legacy)
        install_song_graph({legacy: [], semantic: [song]})
        rewind_to_pre_boundary()

        resume()
        clean = snapshot()
        assert Song.objects.get(pk=song.pk).membership_genre_id == semantic.pk

        rewind_boundary()
        interrupt(interruption)
        resume()

        assert snapshot() == clean
        assert Song.objects.get(pk=song.pk).membership_genre_id == semantic.pk
