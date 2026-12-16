"""
A projection table is only as good as the definition that built it. The fingerprint hashes that definition (columns,
projection SQL and the SQL routines it calls, as stored in the database), so a stored table can be compared with the
code that is deployed. Postgres-only.
"""

import hashlib
from collections.abc import Sequence


def fingerprint(cursor, *, columns: str, projection: str, functions: tuple[str, ...]) -> str:
    definitions = []
    for function in functions:
        # Read from the database, so a migration that only redefines the routine changes the fingerprint.
        cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [function])
        definitions.append(cursor.fetchone()[0])
    return fingerprint_from_definitions(columns=columns, projection=projection, definitions=definitions)


def fingerprint_from_definitions(*, columns: str, projection: str, definitions: Sequence[str]) -> str:
    """Same digest as `fingerprint`, for definitions the caller already read in one query."""
    digest = hashlib.sha256()
    digest.update(columns.encode())
    digest.update(b"\0")
    digest.update(projection.encode())
    for definition in definitions:
        digest.update(b"\0")
        digest.update(definition.encode())
    return digest.hexdigest()
