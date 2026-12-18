"""Run tests against a disposable PostgreSQL database."""

import os

from tests.fixture_settings import *  # noqa: F403

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["POSTGRES_TEST_DATABASE"],
        "USER": os.environ["POSTGRES_TEST_USER"],
        "HOST": os.environ["POSTGRES_TEST_HOST"],
        "PORT": os.environ["POSTGRES_TEST_PORT"],
    }
}
