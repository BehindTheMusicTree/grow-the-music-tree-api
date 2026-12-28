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


def stored(raw: bytes, *, sha256: str | None = None, body: bytes | None = None):
    content_row = ReferenceContent(sha256=sha256 or content.digest(raw), body=body or gzip.compress(raw), size=len(raw))
    return SimpleNamespace(content=content_row)


EDITION = {
    "city": {f"Q{n}": {"status": "active", "label": f'é 中 \U0001f3b5 \\ " }} {n}', "n": n} for n in range(40)},
    "empty": {},
    "place": {"Q1": {"status": "active", "parents": [{"placeId": "Q2", "startYear": None}], "root": True}},
}
KEYS = [("city", "Q0"), ("city", "Q39"), ("place", "Q1"), ("place", "Q404"), ("unknown", "Q1")]


@pytest.mark.parametrize("chunk_size", [1, 7, 65536])
def test_the_selected_objects_are_those_of_the_whole_content(monkeypatch, chunk_size):
    monkeypatch.setattr(content, "_CHUNK", chunk_size)
    edition = stored(content.canonical_bytes(EDITION))
    whole = content.load_content(edition)

    selected = content.load_selected(edition, KEYS)

    assert selected == {
        "city": {"Q0": whole["city"]["Q0"], "Q39": whole["city"]["Q39"]},
        "place": {"Q1": whole["place"]["Q1"]},
    }


def test_nothing_is_selected_from_an_empty_content():
    assert content.load_selected(stored(b"{}"), KEYS) == {}


@pytest.mark.parametrize(
    "altered",
    [
        # The wanted object comes first: the rest is still checked.
        lambda raw: raw.replace(b'"Q39"', b'"Q93"'),
        lambda raw: raw[:-20],
        lambda raw: raw.replace(b'"place":', b'"place";'),
        lambda raw: raw + b"{}",
    ],
)
def test_altered_content_is_detected_while_selecting(altered):
    raw = content.canonical_bytes(EDITION)
    edition = stored(altered(raw), sha256=content.digest(raw))

    with pytest.raises(ValueError, match="sha256"):
        content.load_selected(edition, [("city", "Q0")])


def test_a_truncated_gzip_body_is_refused():
    raw = content.canonical_bytes(EDITION)

    with pytest.raises(EOFError):
        content.load_selected(stored(raw, body=gzip.compress(raw)[:-8]), KEYS)
