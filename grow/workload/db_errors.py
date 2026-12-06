from django.db import Error, connection


def known_sql_failure(error: Error, session: object) -> bool:
    """Only a server rejection on the same live session proves that the statement did not succeed."""
    cause = error.__cause__
    sqlstate = getattr(cause, "sqlstate", None) or getattr(cause, "pgcode", None)
    return bool(
        sqlstate
        and sqlstate not in {"40003", "57P01", "57P02", "57P03"}
        and sqlstate[:2] in {"0A", "21", "22", "23", "25", "2B", "2D", "3B", "40", "42", "55", "57"}
        and connection.connection is session
        and connection.is_usable()
    )
