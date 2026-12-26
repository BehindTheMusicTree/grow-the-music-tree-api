"""Semantic checks of the source differences, beyond their schema."""

from typing import Any


def source_differences_errors(document: dict[str, Any]) -> list[str]:
    """One error per difference repeating the object, field, source and source value of another (null is a value)."""
    errors: list[str] = []
    seen: set[tuple[Any, ...]] = set()
    for row in document["differences"]:
        key = (row["objectId"], row["field"], row["source"], row["sourceValue"])
        if key in seen:
            errors.append(f"differences lists {key[0]!r} {key[1]} from {key[2]!r} with value {key[3]!r} twice")
        seen.add(key)
    return errors
