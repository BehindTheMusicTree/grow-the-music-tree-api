from io import StringIO

import pytest
from django.core.management import call_command


@pytest.mark.django_db
def test_models_and_migrations_agree():
    out = StringIO()

    call_command("makemigrations", "grow", "--check", "--dry-run", verbosity=0, stdout=out)

    assert out.getvalue() == ""
