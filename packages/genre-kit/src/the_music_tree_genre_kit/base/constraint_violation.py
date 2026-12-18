from django.db import IntegrityError


def constraint_violated(error: IntegrityError, constraint_name: str) -> bool:
    """Check the constraint name reported by either PostgreSQL driver."""
    diagnostics = getattr(error.__cause__, "diag", None)
    return getattr(diagnostics, "constraint_name", None) == constraint_name
