"""Every `UPDATE OF user_id` trigger left after the catalogue owner drop is kit-only private scoping (#907).

The kit tables keep `user_id` for private scoping and Grow's CHECK constraints keep it NULL, so these triggers stay as
they are. A new one must be added here with its decision. `graph_track_owner` refuses an owner on an attributed track:
its behaviour is covered by the kit's `test_e02_*` tests, since Grow cannot set an owner at all.
"""

import pytest
from django.db import connection
from django.utils import timezone

from grow.artist_selection_counts.models import ArtistSelectionState
from grow.genre_music.source_gate import SOURCE_LOCK_KEY
from grow.genre_selection_counts.models import GenreSelectionState

pytestmark = pytest.mark.django_db

TRACK = "the_music_tree_genre_kit_track"
PLAYLIST = "the_music_tree_genre_kit_playlist"


def _query(sql, params=None):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def test_inventory_of_triggers_watching_user_id():
    rows = _query(
        "SELECT c.relname, t.tgname FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_attribute a ON a.attrelid = t.tgrelid AND a.attnum = ANY(t.tgattr::int2[]) "
        "WHERE a.attname = 'user_id'"
    )

    assert sorted(rows) == [
        (PLAYLIST, "bump_genre_tree_version"),
        (PLAYLIST, "lock_genre_membership_sources"),
        (TRACK, "graph_track_owner"),
        (TRACK, "grow_artist_selection_begin"),
        (TRACK, "grow_artist_selection_gate"),
        (TRACK, "lock_genre_membership_sources"),
        (TRACK, "selection_source_begin"),
    ]


def _fire_alone(table, trigger):
    """Statement triggers fire even when no row matches, so this runs `trigger` and nothing else."""
    with connection.cursor() as cursor:
        cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
        cursor.execute(f"ALTER TABLE {table} ENABLE TRIGGER {trigger}")
        cursor.execute(f"UPDATE {table} SET user_id = NULL WHERE false")


def _holds_source_lock():
    return bool(
        _query(
            "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() "
            "AND (classid::bigint << 32) + objid::bigint = %s",
            [SOURCE_LOCK_KEY],
        )
    )


@pytest.mark.parametrize(
    ("table", "trigger"),
    [
        (TRACK, "grow_artist_selection_gate"),
        (TRACK, "grow_artist_selection_begin"),
        (TRACK, "lock_genre_membership_sources"),
        (PLAYLIST, "lock_genre_membership_sources"),
    ],
)
def test_owner_update_takes_the_source_lock(table, trigger):
    assert not _holds_source_lock()

    _fire_alone(table, trigger)

    assert _holds_source_lock()


@pytest.mark.parametrize(
    ("trigger", "state", "setting"),
    [
        ("grow_artist_selection_begin", ArtistSelectionState, "grow.artist_selection_source"),
        ("selection_source_begin", GenreSelectionState, "grow.selection_source"),
    ],
)
def test_owner_update_claims_the_selection_source_once_ready(trigger, state, setting):
    state.objects.update_or_create(pk=1, defaults={"ready": True, "rebuilt_on": timezone.now(), "fingerprint": "test"})

    _fire_alone(TRACK, trigger)

    assert _query("SELECT current_setting(%s, true)", [setting]) == _query("SELECT %s::regclass::oid::text", [TRACK])


def test_owner_update_of_a_playlist_bumps_the_genre_tree_version():
    token = "SELECT token FROM grow_genre_tree_version WHERE id = 1"
    before = _query(token)

    _fire_alone(PLAYLIST, "bump_genre_tree_version")

    assert before and _query(token) != before
