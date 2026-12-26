import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from grow.reference.models import ReferenceOwnership, ReferenceState
from tests.integration.reference import fakes

pytestmark = pytest.mark.django_db(transaction=True)

BEFORE = [("grow", "0233_curation_entity_kind_subdivision")]
AFTER = [("grow", "0234_reference_editions")]


def migrate(targets):
    MigrationExecutor(connection).migrate(targets)


@pytest.fixture
def restore_schema():
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    yield
    migrate(leaves)


def test_migration_reverses_while_empty_and_creates_the_singletons(restore_schema):
    migrate(BEFORE)
    migrate(AFTER)

    assert dict(ReferenceOwnership.objects.values_list("domain", "owner")) == {
        "places": "pipeline",
        "genres": "pipeline",
        "tags": "pipeline",
    }
    state = ReferenceState.objects.get()
    assert (state.pk, state.current_region, state.current_genre) == (1, None, None)


def test_migration_refuses_to_drop_editions(restore_schema):
    fakes.seed()

    with pytest.raises(RuntimeError, match="editions"):
        migrate(BEFORE)
