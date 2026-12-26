import pytest
from django.db import IntegrityError, connection, transaction

from grow.reference import service
from tests.integration.reference.fakes import PLACE, Q1

pytestmark = pytest.mark.django_db

STATEMENTS = [
    "UPDATE grow_reference_content SET size = size + 1",
    "DELETE FROM grow_reference_content",
    "UPDATE grow_region_edition SET rules_version = 'other'",
    "DELETE FROM grow_region_edition",
    "UPDATE grow_genre_edition SET rules_version = 'other'",
    "DELETE FROM grow_genre_edition",
    "UPDATE grow_reference_changeset SET reason = 'other' WHERE status = 'published'",
    "DELETE FROM grow_reference_changeset WHERE status = 'published'",
    "UPDATE grow_reference_revision SET object_id = 'Q9'",
    "DELETE FROM grow_reference_revision",
    "INSERT INTO grow_reference_revision (changeset_id, object_type, object_id, after) "
    "SELECT changeset_id, object_type, 'Q9', after FROM grow_reference_revision",
]


@pytest.mark.parametrize("statement", STATEMENTS)
def test_published_history_cannot_be_rewritten(seeded, actor, statement):
    changeset = service.create_changeset(author=actor, reason="review", changes={(PLACE, "Q1"): {**Q1, "end": 1920}})
    service.publish(changeset, actor=actor)

    with pytest.raises(IntegrityError, match="immutable"), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(statement)
