"""Canonical form of a reference edition content, and the check of an exported edition beyond its schema."""

import hashlib
import json
from typing import Any


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def reference_edition_errors(document: dict[str, Any]) -> list[str]:
    """Check that `sha256` is the digest of the canonical bytes of `content`."""
    try:
        raw = canonical_bytes(document["content"])
    except ValueError:
        return ["content has no canonical form"]
    return [] if digest(raw) == document["sha256"] else ["sha256 does not match the content"]
