import os
from enum import StrEnum

from django.core.exceptions import ImproperlyConfigured


class Environment(StrEnum):
    LOCAL = "local"
    STAGING = "staging"
    PRODUCTION = "production"


def grow_environment() -> Environment:
    """The deployment this process runs in, read at startup. Reference exports carry it."""
    try:
        return Environment(os.environ.get("GROW_ENVIRONMENT"))
    except ValueError:
        raise ImproperlyConfigured(f"GROW_ENVIRONMENT must be one of {', '.join(Environment)}.") from None
