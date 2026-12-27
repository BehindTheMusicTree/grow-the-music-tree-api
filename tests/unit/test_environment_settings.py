from runpy import run_module

import pytest
from django.core.exceptions import ImproperlyConfigured

INVALID_MESSAGE = "GROW_ENVIRONMENT must be one of local, staging, production."


@pytest.fixture
def required_env(monkeypatch):
    for key in (
        "SECRET_KEY",
        "PIPELINE_API_KEY",
        "CURATION_API_KEY",
        "GOOGLE_OAUTH_CLIENT_ID",
        "ADMIN_GOOGLE_SUB",
        "YOUTUBE_API_KEY",
    ):
        monkeypatch.setenv(key, "test")
    monkeypatch.setenv("DATABASE_URL", "postgres://x:x@localhost:5432/x")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setenv("TRUSTED_PROXY_COUNT", "0")
    return monkeypatch


@pytest.mark.parametrize("value", ["local", "staging", "production"])
def test_environment_is_read_from_env(required_env, value):
    required_env.setenv("GROW_ENVIRONMENT", value)

    assert run_module("grow.settings")["GROW_ENVIRONMENT"] == value


@pytest.mark.parametrize("value", [None, "", "prod", "Production"])
def test_missing_or_unknown_environment_is_refused(required_env, value):
    if value is None:
        required_env.delenv("GROW_ENVIRONMENT", raising=False)
    else:
        required_env.setenv("GROW_ENVIRONMENT", value)

    with pytest.raises(ImproperlyConfigured, match=INVALID_MESSAGE):
        run_module("grow.settings")
