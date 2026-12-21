import math

from django.db.utils import OperationalError
from psycopg.errors import LockNotAvailable, QueryCanceled
from rest_framework.exceptions import APIException, Throttled
from the_music_tree_api_kit.view.error.exception_handler import custom_exception_handler


class QueryTimeout(APIException):
    status_code = 503
    default_detail = "The request took too long to process. Try again."
    default_code = "query_timeout"


class CurationBusy(APIException):
    status_code = 503
    default_detail = "Curation temporarily busy. Please try again shortly."
    default_code = "curation_busy"


def exception_handler(exc, context):
    """A statement_timeout cancel frees the worker; report it as retryable instead of a 500."""
    if isinstance(exc, OperationalError) and isinstance(exc.__cause__, QueryCanceled):
        exc = QueryTimeout()
    # The curation write lock is held by a region map publication or another write, and the wait was bounded.
    if isinstance(exc, OperationalError) and isinstance(exc.__cause__, LockNotAvailable):
        exc = CurationBusy()
    response = custom_exception_handler(exc, context)
    if isinstance(exc, Throttled) and exc.wait is not None and response is not None:
        # The kit's error envelope drops the headers DRF attaches to a throttled exception; clients need the wait.
        response["Retry-After"] = str(math.ceil(exc.wait))
    return response
