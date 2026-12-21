from django.db.utils import OperationalError
from psycopg.errors import LockNotAvailable, QueryCanceled

from grow.view.error.exception_handler import exception_handler


def test_statement_timeout_maps_to_503():
    error = OperationalError("canceling statement due to statement timeout")
    error.__cause__ = QueryCanceled()

    response = exception_handler(error, {})

    assert response.status_code == 503


def test_curation_lock_wait_maps_to_503_curation_busy():
    error = OperationalError("canceling statement due to lock timeout")
    error.__cause__ = LockNotAvailable()

    response = exception_handler(error, {})

    assert response.status_code == 503
    assert "curation_busy" in response.content.decode()
