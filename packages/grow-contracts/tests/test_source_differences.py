import pytest
from the_music_tree_grow_contracts import first_error, source_differences_errors


def _difference(**values) -> dict:
    return {
        "objectId": "Q10",
        "objectLabel": "Exampleland",
        "objectKind": None,
        "field": "end_year",
        "source": "wikidata",
        "sourceValue": None,
        "suggestedValue": None,
        "referenceValue": "1983",
        "valueLabel": None,
        **values,
    }


def _document(*differences: dict) -> dict:
    return {"objectType": "place", "differences": list(differences)}


@pytest.mark.parametrize(
    "document",
    [_document(), _document(_difference(), _difference(field="label", sourceValue="a", suggestedValue="a"))],
    ids=["empty", "two-fields"],
)
def test_valid_documents(document):
    assert first_error("source_differences", document) is None
    assert source_differences_errors(document) == []


@pytest.mark.parametrize(
    "document",
    [
        {"objectType": "genre", "differences": []},
        _document(_difference(field="colour")),
        _document(_difference(objectId="Q 10")),
        _document(_difference(objectId="Q10\n")),
        _document(_difference(source="wikidata\n")),
        _document(_difference(source="Wikidata")),
        _document(_difference(referenceValue=1983)),
        _document({k: v for k, v in _difference().items() if k != "valueLabel"}),
        _document(_difference(extra=1)),
    ],
    ids=[
        "object-type",
        "field",
        "spaced-id",
        "newline-id",
        "newline-source",
        "source",
        "number",
        "missing-key",
        "unknown-key",
    ],
)
def test_invalid_documents(document):
    assert first_error("source_differences", document) is not None


def test_a_repeated_difference_is_reported_with_null_values():
    document = _document(_difference(), _difference(referenceValue="1900"))

    assert first_error("source_differences", document) is None
    assert len(source_differences_errors(document)) == 1


@pytest.mark.parametrize("value", ["a\x00b", "\ud800"], ids=["nul", "lone-surrogate"])
def test_a_string_no_database_holds_is_reported(value):
    document = _document(_difference(sourceValue=value))

    assert len(source_differences_errors(document)) == 1
