"""Canonical form of an edition content, `{object_type: {object_id: value}}`."""

import codecs
import gzip
import hashlib
import io
import json
from collections import defaultdict
from collections.abc import Iterable, Iterator

from the_music_tree_grow_contracts import canonical_bytes, digest

from grow.reference.errors import ReferenceCode, ReferenceRefused

__all__ = [
    "STATUSES",
    "canonical_bytes",
    "check_text",
    "check_value",
    "digest",
    "load_content",
    "load_raw",
    "load_selected",
]

STATUSES = ("active", "retired")

_CHUNK = 64 * 1024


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
    """Check the JSON types and retirement metadata the engine owns in an object value."""
    if not isinstance(value, dict) or value.get("status") not in STATUSES:
        raise ReferenceRefused(ReferenceCode.INVALID_VALUE)
    retired = value["status"] == "retired"
    if retired != ("replacedBy" in value) or retired != ("retirementReason" in value):
        raise ReferenceRefused(ReferenceCode.INVALID_VALUE)
    reason = value.get("retirementReason")
    if retired and (not isinstance(reason, str) or not reason.strip()):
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


class _Reader:
    """A canonical content read value by value, hashing every byte of it."""

    def __init__(self, body: bytes):
        self._stream = gzip.GzipFile(fileobj=io.BytesIO(body))
        self._sha256 = hashlib.sha256()
        self._decode = codecs.getincrementaldecoder("utf-8")().decode
        self._json = json.JSONDecoder()
        self._text = ""
        self._at = 0

    def _fill(self) -> bool:
        chunk = self._stream.read(_CHUNK)
        self._sha256.update(chunk)
        self._text = self._text[self._at :] + self._decode(chunk, final=not chunk)
        self._at = 0
        return bool(chunk)

    def _peek(self) -> str:
        while self._at >= len(self._text):
            if not self._fill():
                return ""
        return self._text[self._at]

    def _expect(self, char: str) -> None:
        if self._peek() != char:
            raise ValueError("Reference content is not canonical")
        self._at += 1

    def value(self):
        """A string or an object: neither decodes before its last character is read."""
        while True:
            try:
                value, self._at = self._json.raw_decode(self._text, self._at)
                return value
            except json.JSONDecodeError:
                if not self._fill():
                    raise

    def members(self) -> Iterator[str]:
        """The keys of the object starting here. The caller reads each value before asking for the next key."""
        self._expect("{")
        separator = ""
        while self._peek() != "}":
            if separator:
                self._expect(separator)
            separator = ","
            key = self.value()
            self._expect(":")
            yield key
        self._at += 1

    def end(self) -> None:
        if self._peek():
            raise ValueError("Reference content is not canonical")

    def sha256(self) -> str:
        while chunk := self._stream.read(_CHUNK):
            self._sha256.update(chunk)
        return self._sha256.hexdigest()


def load_selected(edition, keys: Iterable[tuple[str, str]]) -> dict:
    """The `(object_type, object_id)` objects of `keys` found in an edition, without holding its whole content.

    Shaped as `load_content`, and checked against its sha256 the same way.
    """
    wanted = defaultdict(set)
    for object_type, object_id in keys:
        wanted[object_type].add(object_id)
    stored = edition.content
    reader = _Reader(bytes(stored.body))
    selected: dict = {}
    error = None
    try:
        for object_type in reader.members():
            for object_id in reader.members():
                value = reader.value()
                if object_id in wanted.get(object_type, ()):
                    selected.setdefault(object_type, {})[object_id] = value
        reader.end()
    except ValueError as e:
        error = e
    # An altered content is reported as such, however far the reading got.
    if reader.sha256() != stored.sha256:
        raise ValueError(f"Reference content does not match its sha256 {stored.sha256}")
    if error:
        raise error
    return selected
