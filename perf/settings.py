from grow.database_settings import CONNECTION_OPTIONS, postgres_database
from tests.settings import *  # noqa: F403

DATABASES = {"default": postgres_database("PERF_DATABASE_URL")}
# Same options as grow/settings.py: the gate measures the production connection configuration.
DATABASES["default"]["OPTIONS"] = {"options": CONNECTION_OPTIONS}
