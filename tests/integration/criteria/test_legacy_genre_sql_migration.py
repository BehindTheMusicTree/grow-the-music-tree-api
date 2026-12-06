from importlib import import_module

import pytest
from django.db import connection, transaction

migration = import_module("grow.migrations.0189_drop_legacy_genre_sql")

pytestmark = pytest.mark.django_db


def sql_objects():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('grow_effective_genre(uuid)'::regprocedure)")
        effective_genre = cursor.fetchone()[0]
        cursor.execute("SELECT tgname FROM pg_trigger WHERE tgname LIKE 'grow_song_genre_%' AND NOT tgisinternal")
        triggers = {row[0] for row in cursor.fetchall()}
    return effective_genre, triggers


def test_attribution_sql_and_trigger_reversal():
    removed = {name for name, _ in migration.LEGACY_TRIGGERS}
    effective_genre, triggers = sql_objects()
    assert "the_music_tree_genre_kit_genregraphattribution" in effective_genre
    assert "the_music_tree_genre_kit_track" not in effective_genre
    assert "CASE WHEN" not in effective_genre
    assert removed.isdisjoint(triggers)
    assert {"grow_song_genre_fill", "grow_song_genre_guard", "grow_song_genre_genregraphattribution_insert"} <= triggers

    with transaction.atomic(), connection.schema_editor() as editor:
        migration.restore_legacy_sql(None, editor)
        restored_function, restored_triggers = sql_objects()
        assert "CASE WHEN EXISTS" in restored_function
        assert removed <= restored_triggers
        migration.remove_legacy_sql(None, editor)
    assert sql_objects() == (effective_genre, triggers)
