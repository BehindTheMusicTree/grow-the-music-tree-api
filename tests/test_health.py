import tomllib

import pytest
from django.conf import settings


@pytest.mark.django_db
def test_health_check_returns_ok(client):
    response = client.get("/health/")

    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


@pytest.mark.django_db
def test_health_version_matches_pyproject(client):
    with open(settings.BASE_DIR / "pyproject.toml", "rb") as f:
        expected = tomllib.load(f)["project"]["version"]

    assert client.get("/health/").json()["version"] == expected


@pytest.mark.django_db
def test_health_reports_configured_development_version(client, settings):
    settings.APP_VERSION = "19.0.0-dev.5aa05fa"

    assert client.get("/health/").json()["version"] == "19.0.0-dev.5aa05fa"


@pytest.mark.django_db
def test_health_cache_failure_is_degraded_but_200(client, monkeypatch):
    def fail(*args, **kwargs):
        raise ConnectionError("redis down")

    monkeypatch.setattr("grow.view.health.cache.set", fail)

    response = client.get("/health/")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["cache"] == {"status": "error", "message": "redis down"}
    assert body["checks"]["database"]["status"] == "ok"


@pytest.mark.django_db
def test_health_cache_returning_wrong_value_is_degraded(client, monkeypatch):
    monkeypatch.setattr("grow.view.health.cache.get", lambda *args, **kwargs: None)

    body = client.get("/health/").json()

    assert body["status"] == "degraded"
    assert body["checks"]["cache"]["status"] == "error"


@pytest.mark.django_db
def test_health_database_failure_is_unhealthy_503(client, monkeypatch):
    monkeypatch.setattr("grow.view.health.HealthCheckView._check_database", lambda self, health_status: False)

    response = client.get("/health/")

    assert response.status_code == 503
    assert response.json()["status"] == "unhealthy"
