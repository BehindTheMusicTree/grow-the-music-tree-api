import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("grow", "0189_remove_entity_membership_overrides")]
AFTER = [("grow", "0190_drop_genre_trees_import")]


pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.mark.django_db(transaction=True)
def test_legacy_import_removal_waits_for_active_work_and_preserves_other_runs():
    apps = migrate(BEFORE)
    runs = apps.get_model("grow", "BulkImportRun").objects
    attempts = apps.get_model("grow", "ImportAttempt").objects
    payloads = apps.get_model("grow", "GenreTreeImportPayload").objects
    try:
        legacy = runs.create(kind="genre_trees")
        songs = runs.create(kind="songs")
        payloads.create(run_id=legacy.pk, payload={})
        attempt = attempts.create(run_id=legacy.pk, kind="genre_trees", mode="full", attempt=1, state="committing")
        attempts.create(run_id=songs.pk, kind="songs", mode="full", attempt=1, state="queued")

        with pytest.raises(RuntimeError, match="A genre trees import is still running"):
            migrate(AFTER)
        assert runs.filter(pk=legacy.pk).exists()
        assert payloads.filter(run_id=legacy.pk).exists()

        attempts.filter(pk=attempt.pk).update(state="succeeded")
        apps = migrate(AFTER)

        remaining = apps.get_model("grow", "BulkImportRun").objects
        assert not remaining.filter(pk=legacy.pk).exists()
        assert remaining.filter(pk=songs.pk).exists()
        assert "grow_genre_tree_import_payload" not in connection.introspection.table_names()
    finally:
        attempts.filter(kind="genre_trees", state="committing").update(state="failed")
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
