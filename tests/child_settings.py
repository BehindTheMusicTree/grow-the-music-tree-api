import os

import dj_database_url

from tests.settings import *  # noqa: F403

# Settings of the child interpreters that tests start: the session container's URL comes from the environment.
DATABASES = {"default": dj_database_url.parse(os.environ["POSTGRES_TEST_DATABASE_URL"])}
