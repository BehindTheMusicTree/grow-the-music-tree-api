import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("grow", "0218_drop_catalogue_owner_columns")]
AFTER = [("grow", "0219_clear_retired_silver_telemetry")]

SPLIT_STEP = {
    "stage": "resolving_wikidata_silver",
    "startedAt": "2026-11-20T12:00:00Z",
    "finishedAt": None,
    "state": "running",
}
RETIRED_STEP = {**SPLIT_STEP, "stage": "building_wikidata_silver"}


pytestmark = pytest.mark.usefixtures("pre_retirement_db")


def migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


class TestClearRetiredSilverTelemetry(TransactionTestCase):
    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_migration_clears_only_runs_with_retired_telemetry(self):
        apps = migrate(BEFORE)
        runs = apps.get_model("grow", "PipelineRunRequest").objects

        def create(telemetry):
            return runs.create(kind="full", trigger="manual", status="succeeded", step_telemetry=telemetry).uuid

        legacy = create({"variant": "legacy_silver", "foreground": [], "wikidata": []})
        retired_stage = create({"variant": "split_silver", "foreground": [], "wikidata": [RETIRED_STEP]})
        valid = create({"variant": "split_silver", "foreground": [], "wikidata": [SPLIT_STEP]})
        bronze = create({"variant": "bronze_only", "foreground": [], "wikidata": []})
        empty = create(None)

        apps = migrate(AFTER)
        runs = apps.get_model("grow", "PipelineRunRequest").objects

        assert runs.get(uuid=legacy).step_telemetry is None
        assert runs.get(uuid=retired_stage).step_telemetry is None
        assert runs.get(uuid=valid).step_telemetry == {
            "variant": "split_silver",
            "foreground": [],
            "wikidata": [SPLIT_STEP],
        }
        assert runs.get(uuid=bronze).step_telemetry == {"variant": "bronze_only", "foreground": [], "wikidata": []}
        assert runs.get(uuid=empty).step_telemetry is None
