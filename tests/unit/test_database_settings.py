from runpy import run_module

import pytest
from django.core.exceptions import ImproperlyConfigured

from grow.database_settings import CONNECTION_OPTIONS, postgres_database


@pytest.mark.parametrize("background_backend", ["legacy", "postgres"])
@pytest.mark.parametrize("url", ["sqlite:///:memory:", "mysql://localhost/grow"])
def test_runtime_settings_reject_non_postgres_databases(monkeypatch, background_backend, url):
    for key in (
        "SECRET_KEY",
        "PIPELINE_API_KEY",
        "CURATION_API_KEY",
        "GOOGLE_OAUTH_CLIENT_ID",
        "ADMIN_GOOGLE_SUB",
        "YOUTUBE_API_KEY",
    ):
        monkeypatch.setenv(key, "test")
    monkeypatch.setenv("GROW_BACKGROUND_BACKEND", background_backend)
    monkeypatch.setenv("TRUSTED_PROXY_COUNT", "0")
    monkeypatch.setenv("GROW_ENVIRONMENT", "local")
    monkeypatch.setenv("DATABASE_URL", url)

    with pytest.raises(ImproperlyConfigured, match="DATABASE_URL must configure a PostgreSQL database"):
        run_module("grow.settings")


def test_postgres_database_keeps_connection_configuration(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://localhost/grow?sslmode=require")

    config = postgres_database("DATABASE_URL", conn_max_age=600)

    assert config["ENGINE"] == "django.db.backends.postgresql"
    assert config["NAME"] == "grow"
    assert config["CONN_MAX_AGE"] == 600
    assert config["OPTIONS"]["sslmode"] == "require"


def test_connection_options_cancel_queries_of_vanished_clients():
    # A deploy killed mid-migration must not leave its backend running after its client is gone.
    assert CONNECTION_OPTIONS == "-c jit=off -c client_connection_check_interval=10s"
