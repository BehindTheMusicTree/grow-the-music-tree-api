import re
from runpy import run_module

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from grow.rest_framework_settings import REST_FRAMEWORK

INVALID_MESSAGE = "TRUSTED_PROXY_COUNT must be a non-negative integer."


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
    monkeypatch.setenv("GROW_ENVIRONMENT", "local")
    return monkeypatch


@pytest.mark.parametrize(("value", "expected"), [("0", 0), ("2", 2)])
def test_trusted_proxy_count_reaches_drf_num_proxies(required_env, value, expected):
    required_env.setenv("TRUSTED_PROXY_COUNT", value)

    loaded = run_module("grow.settings")

    assert loaded["REST_FRAMEWORK"]["NUM_PROXIES"] == expected


def test_shared_rest_framework_dict_is_not_mutated(required_env):
    required_env.setenv("TRUSTED_PROXY_COUNT", "2")

    run_module("grow.settings")

    assert "NUM_PROXIES" not in REST_FRAMEWORK


@pytest.mark.parametrize("value", [None, "", "-1", "1.5", " 2", "+2", "two", "\u0662"])
def test_invalid_trusted_proxy_count_fails_at_startup(required_env, value):
    if value is None:
        required_env.delenv("TRUSTED_PROXY_COUNT", raising=False)
    else:
        required_env.setenv("TRUSTED_PROXY_COUNT", value)

    with pytest.raises(ImproperlyConfigured, match=re.escape(INVALID_MESSAGE)) as excinfo:
        run_module("grow.settings")

    # The message must not echo the raw value back into logs.
    if value:
        assert value not in str(excinfo.value)


def test_test_settings_declare_direct_connections():
    assert settings.REST_FRAMEWORK["NUM_PROXIES"] == 0
