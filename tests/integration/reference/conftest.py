import pytest
from django.contrib.auth import get_user_model

from tests.integration.reference import fakes


@pytest.fixture
def actor(db):
    return get_user_model().objects.create_user(username="curator")


@pytest.fixture
def fake_domains(monkeypatch):
    fakes.register(monkeypatch)


@pytest.fixture
def seeded(db, fake_domains):
    return fakes.seed()
