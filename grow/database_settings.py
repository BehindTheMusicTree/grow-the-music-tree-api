import os

import dj_database_url
from django.core.exceptions import ImproperlyConfigured


def postgres_database(variable: str, *, conn_max_age: int = 0) -> dj_database_url.DBConfig:
    config = dj_database_url.parse(os.environ[variable], conn_max_age=conn_max_age)
    if config["ENGINE"] != "django.db.backends.postgresql":
        raise ImproperlyConfigured(f"{variable} must configure a PostgreSQL database")
    return config
