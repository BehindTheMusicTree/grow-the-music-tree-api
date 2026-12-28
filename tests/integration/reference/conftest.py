import pytest
from django.contrib.auth import get_user_model

from grow.authentication.ApiKeyAuthentication import CURATION_BOT_USERNAME
from grow.model.user.UserProfile import UserProfile
from grow.reference.models import ReferenceOwnership, ReferenceState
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


@pytest.fixture
def curation_bot(db):
    """The curation key's user, which migration 0123 seeds and transactional tests flush."""
    bot, _ = get_user_model().objects.get_or_create(username=CURATION_BOT_USERNAME)
    UserProfile.objects.get_or_create(user=bot, defaults={"pseudo": CURATION_BOT_USERNAME})
    return bot


@pytest.fixture
def importer(db):
    """`places` owned by the pipeline."""
    ReferenceOwnership.objects.update_or_create(domain="places", defaults={"owner": ReferenceOwnership.Owner.PIPELINE})
    ReferenceState.objects.get_or_create(pk=1)
