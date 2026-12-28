"""Canonical form of an edition content, `{object_type: {object_id: value}}`."""

import gzip
import json

from the_music_tree_grow_contracts import canonical_bytes, digest

from grow.reference.errors import ReferenceCode, ReferenceRefused

__all__ = ["STATUSES", "canonical_bytes", "check_text", "check_value", "digest", "load_content", "load_raw"]

STATUSES = ("active", "retired")


def check_text(text: str) -> None:
    # Postgres stores neither NUL characters nor lone surrogates.
    if "\x00" in text or any("\ud800" <= char <= "\udfff" for char in text):
        raise ReferenceRefused(ReferenceCode.INVALID_VALUE)


def _check_json(value) -> None:
    # Floats are refused: `jsonb` rewrites them, which would change the digest.
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ReferenceRefused(ReferenceCode.INVALID_VALUE)
            check_text(key)
            _check_json(item)
    elif isinstance(value, list):
        for item in value:
            _check_json(item)
    elif isinstance(value, str):
        check_text(value)
    elif value is not None and not isinstance(value, int):
        raise ReferenceRefused(ReferenceCode.INVALID_VALUE)


def check_value(value) -> None:
    """Check what the engine owns in an object value: its JSON types, `status` and `replacedBy`."""
    if not isinstance(value, dict) or value.get("status") not in STATUSES:
        raise ReferenceRefused(ReferenceCode.INVALID_VALUE)
    if ("replacedBy" in value) != (value["status"] == "retired"):
        raise ReferenceRefused(ReferenceCode.INVALID_VALUE)
    if not isinstance(value.get("replacedBy"), str | None):
        raise ReferenceRefused(ReferenceCode.INVALID_VALUE)
    _check_json(value)


def load_raw(edition) -> bytes:
    """Read the canonical bytes of a region or genre edition, checked against its sha256."""
    stored = edition.content
    raw = gzip.decompress(bytes(stored.body))
    if digest(raw) != stored.sha256:
        raise ValueError(f"Reference content does not match its sha256 {stored.sha256}")
    return raw


def load_content(edition) -> dict:
    return json.loads(load_raw(edition))
