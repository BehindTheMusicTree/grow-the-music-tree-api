import pytest

from the_music_tree_grow_contracts import (
    canonical_bytes,
    digest,
    first_error,
    reference_edition_errors,
)

SHA = "a" * 64
CONTENT = {"fake_place": {"Q1": {"status": "active", "name": "Évry"}}}


def edition(**changes):
    return {
        "schemaVersion": 1,
        "environment": "staging",
        "kind": "genre",
        "number": 58,
        "sha256": digest(canonical_bytes(CONTENT)),
        "rulesVersion": "g1",
        "publishedOn": "2026-12-26T10:00:00Z",
        "changeset": "0199d2a4-7b1e-7000-8000-000000000001",
        "regionEdition": {"number": 12, "sha256": SHA},
        "licenses": [{"credit": "c", "license": "l", "licenseUrl": None, "sourceUrl": None, "citation": None}],
        "content": CONTENT,
        **changes,
    }


def changeset(**changes):
    return {
        "schemaVersion": 1,
        "environment": "production",
        "uuid": "0199d2a4-7b1e-7000-8000-000000000001",
        "status": "draft",
        "origin": "manual",
        "reason": "fix",
        "author": None,
        "publishedBy": None,
        "createdOn": "2026-12-26T10:00:00Z",
        "reverts": None,
        "base": {"regionEdition": 12, "genreEdition": None},
        "contentSha256": SHA,
        "regionEdition": None,
        "genreEdition": None,
        "revisions": [{"objectType": "fake_place", "objectId": "Q1", "before": None, "after": {"status": "active"}}],
        **changes,
    }


def test_canonical_bytes_sorts_keys_and_keeps_accents():
    assert canonical_bytes({"b": 1, "a": "é"}) == '{"a":"é","b":1}'.encode()


def test_valid_documents():
    assert first_error("reference_edition", edition()) is None
    assert first_error("reference_edition", edition(kind="region", regionEdition=None)) is None
    assert first_error("changeset", changeset()) is None
    assert reference_edition_errors(edition()) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"regionEdition": None},
        {"kind": "region"},
        {"environment": "prod"},
        {"extra": 1},
        {"content": {"fake_place": {"Q1": {"name": "no status"}}}},
    ],
)
def test_invalid_editions(changes):
    assert first_error("reference_edition", edition(**changes)) is not None


@pytest.mark.parametrize("changes", [{"extra": 1}, {"status": "closed"}, {"revisions": []}])
def test_invalid_changesets(changes):
    assert first_error("changeset", changeset(**changes)) is not None


def test_wrong_sha256_is_reported():
    assert reference_edition_errors(edition(sha256=SHA)) == ["sha256 does not match the content"]


def test_content_without_canonical_form_is_reported():
    document = edition(content={"fake_place": {"Q1": {"status": "\ud800"}}})

    assert reference_edition_errors(document) == ["content has no canonical form"]
