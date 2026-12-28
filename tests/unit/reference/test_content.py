import gzip
from types import SimpleNamespace

import pytest

from grow.reference import content
from grow.reference.errors import ReferenceRefused
from grow.reference.models import ReferenceContent


def test_digest_ignores_key_order():
    first = {"t": {"a": {"status": "active", "n": 1}, "b": {"status": "active"}}}
    second = {"t": {"b": {"status": "active"}, "a": {"n": 1, "status": "active"}}}

    assert content.digest(content.canonical_bytes(first)) == content.digest(content.canonical_bytes(second))


@pytest.mark.parametrize("value", [{"status": "active", "n": 1.5}, {"status": "active", "n": [{"x": float("nan")}]}])
def test_floats_are_refused(value):
    with pytest.raises(ReferenceRefused):
        content.check_value(value)


def test_altered_body_is_detected():
    raw = content.canonical_bytes({"t": {}})
    stored = ReferenceContent(sha256=content.digest(raw), body=gzip.compress(b'{"t":1}'), size=len(raw))

    with pytest.raises(ValueError, match="sha256"):
        content.load_content(SimpleNamespace(content=stored))
