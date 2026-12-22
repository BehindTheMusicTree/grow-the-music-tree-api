import tomllib
from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

from grow.app_version import resolve_app_version

BASE_DIR = Path(__file__).resolve().parents[2]


def test_env_version_takes_precedence_over_pyproject(monkeypatch):
    monkeypatch.setenv("APP_VERSION", "19.0.0+dev.5aa05fa")

    assert resolve_app_version(BASE_DIR) == "19.0.0+dev.5aa05fa"


def test_pyproject_version_is_used_without_env(monkeypatch):
    monkeypatch.delenv("APP_VERSION", raising=False)

    with open(BASE_DIR / "pyproject.toml", "rb") as pyproject:
        assert resolve_app_version(BASE_DIR) == tomllib.load(pyproject)["project"]["version"]


@pytest.mark.parametrize("value", ["19.0", "v19.0.0", "19.0.0-dev..1"])
def test_env_version_must_be_semver(monkeypatch, value):
    monkeypatch.setenv("APP_VERSION", value)

    with pytest.raises(ImproperlyConfigured):
        resolve_app_version(BASE_DIR)
