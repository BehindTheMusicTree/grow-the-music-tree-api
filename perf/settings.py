from grow.database_settings import postgres_database
from tests.settings import *  # noqa: F403

DATABASES = {"default": postgres_database("PERF_DATABASE_URL")}
# Same as grow/settings.py: production connections run with jit=off, so the gate must measure without JIT.
DATABASES["default"]["OPTIONS"] = {"options": "-c jit=off"}
