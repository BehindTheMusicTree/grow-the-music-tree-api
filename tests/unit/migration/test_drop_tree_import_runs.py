import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("grow", "0191_song_genre_trigger_empty_scope")]
AFTER = [("grow", "0192_genre_graph_import_run")]


pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.mark.django_db(transaction=True)
def test_frozen_tree_runs_are_dropped_and_other_runs_kept():
    runs = migrate(BEFORE).get_model("grow", "ImportRun").objects
    try:
        runs.create(kind="global_tree", count=10)
        runs.create(kind="regional_tree", count=3)
        songs = runs.create(kind="songs", count=5, skipped_count=0)

        remaining = migrate(AFTER).get_model("grow", "ImportRun").objects

        assert list(remaining.values_list("pk", flat=True)) == [songs.pk]
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
