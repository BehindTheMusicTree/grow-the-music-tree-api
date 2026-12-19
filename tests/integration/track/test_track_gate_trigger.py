import pytest
from django.db import connection


@pytest.mark.django_db
def test_membership_gate_keeps_its_insert_delete_and_truncate_coverage_after_the_genre_drop():
    # DROP COLUMN ... CASCADE removes a trigger whose UPDATE OF list names the dropped column; migration 0212
    # rebuilds the gate on the remaining columns so the verification lock still covers those writes.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_get_triggerdef(oid) FROM pg_trigger "
            "WHERE tgname = 'lock_genre_membership_sources' AND tgrelid = 'the_music_tree_genre_kit_track'::regclass"
        )
        (definition,) = cursor.fetchone()
    assert "INSERT" in definition
    assert "DELETE" in definition
    assert "UPDATE OF uuid, user_id" in definition
    assert "TRUNCATE" in definition
