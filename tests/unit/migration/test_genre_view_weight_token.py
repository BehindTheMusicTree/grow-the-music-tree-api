"""`0240_guard_genre_view_weight_token` and its reversal."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def rotates_on_empty_weight_write() -> bool:
    with connection.cursor() as cursor:
        cursor.execute("SELECT token FROM grow_genre_tree_version WHERE id = 1")
        before = cursor.fetchone()[0]
        cursor.execute("DELETE FROM grow_genre_view_weight WHERE FALSE")
        cursor.execute("SELECT token FROM grow_genre_tree_version WHERE id = 1")
        return cursor.fetchone()[0] != before


def test_guard_applies_reverses_and_reapplies():
    rotations = []
    for target in ("0240_guard_genre_view_weight_token", "0239_retire_playlists", "0240_guard_genre_view_weight_token"):
        MigrationExecutor(connection).migrate([("grow", target)])
        rotations.append(rotates_on_empty_weight_write())

    assert rotations == [False, True, False]
