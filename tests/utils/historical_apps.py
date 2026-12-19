from django.db import connection
from django.db.migrations.loader import MigrationLoader

# Columns that a later migration drops from the test database (grow 0211). The historical state
# still declares them, so its models would select a column that does not exist.
DROPPED_LATER = (("genre", "last_seen_run"),)


def historical_apps(target: tuple[str, str]):
    state = MigrationLoader(connection).project_state(target)
    for model_name, field_name in DROPPED_LATER:
        state.remove_field("grow", model_name, field_name)
    return state.apps
