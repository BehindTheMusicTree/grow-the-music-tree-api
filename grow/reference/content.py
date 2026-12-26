"""Canonical form of an edition content, `{object_type: {object_id: value}}`."""

import gzip
import hashlib
import json

from grow.reference.errors import ReferenceRefused

STATUSES = ("active", "retired")


def canonical_bytes(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _check_json(value) -> None:
    # Floats are refused: `jsonb` rewrites them, which would change the digest.
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ReferenceRefused("invalid_value")
            _check_json(item)
    elif isinstance(value, list):
        for item in value:
            _check_json(item)
    elif value is not None and not isinstance(value, str | int):
        raise ReferenceRefused("invalid_value")


def check_value(value) -> None:
    """Check what the engine owns in an object value: its JSON types, `status` and `replacedBy`."""
    if not isinstance(value, dict) or value.get("status") not in STATUSES:
        raise ReferenceRefused("invalid_value")
    if ("replacedBy" in value) != (value["status"] == "retired"):
        raise ReferenceRefused("invalid_value")
    if not isinstance(value.get("replacedBy"), str | None):
        raise ReferenceRefused("invalid_value")
    _check_json(value)


def load_content(edition) -> dict:
    """Read the content of a region or genre edition, checked against its sha256."""
    stored = edition.content
    raw = gzip.decompress(bytes(stored.body))
    if digest(raw) != stored.sha256:
        raise ValueError(f"Reference content does not match its sha256 {stored.sha256}")
    return json.loads(raw)
