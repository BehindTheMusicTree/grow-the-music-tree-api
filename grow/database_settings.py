import os

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

# jit=off: the tree query's inflated cost estimate makes Postgres JIT-compile it (~3 s for ~0.6 s of work).
# client_connection_check_interval: a backend whose client vanished (killed deploy, dropped request) is cancelled
# within 10 s instead of running to the end, so a migration cannot outlive its deploy.
CONNECTION_OPTIONS = "-c jit=off -c client_connection_check_interval=10s"


def postgres_database(variable: str, *, conn_max_age: int = 0) -> dj_database_url.DBConfig:
    config = dj_database_url.parse(os.environ[variable], conn_max_age=conn_max_age)
    if config["ENGINE"] != "django.db.backends.postgresql":
        raise ImproperlyConfigured(f"{variable} must configure a PostgreSQL database")
    return config
