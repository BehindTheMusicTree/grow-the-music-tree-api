from grow.database_settings import postgres_database
from tests.settings import *  # noqa: F403

# Settings of the child interpreters that tests start: the session container's URL comes from the environment.
DATABASES = {"default": postgres_database("POSTGRES_TEST_DATABASE_URL")}
