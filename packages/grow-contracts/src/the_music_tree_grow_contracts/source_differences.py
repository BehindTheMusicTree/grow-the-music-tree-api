"""Semantic checks of the source differences, beyond their schema."""

import re
from typing import Any

# NUL and lone surrogates are valid JSON but no database text.
_UNSTORABLE = re.compile("[\\x00\\ud800-\\udfff]")


def source_differences_errors(document: dict[str, Any]) -> list[str]:
    """One error per string that cannot be stored, and per difference repeating the object, field, source and source
    value of another (null is a value)."""
    errors: list[str] = []
    seen: set[tuple[Any, ...]] = set()
    for row in document["differences"]:
        errors.extend(
            f"{name} of {row['objectId']!r} holds a NUL or a surrogate character"
            for name, value in row.items()
            if isinstance(value, str) and _UNSTORABLE.search(value)
        )
        key = (row["objectId"], row["field"], row["source"], row["sourceValue"])
        if key in seen:
            errors.append(f"differences lists {key[0]!r} {key[1]} from {key[2]!r} with value {key[3]!r} twice")
        seen.add(key)
    return errors
