import pytest
from the_music_tree_grow_contracts import first_error, places_errors


def _document(places: dict[str, str]) -> dict:
    return {"places": [{"identifier": identifier, "placeId": target} for identifier, target in places.items()]}


def test_valid_places_with_an_alias():
    document = _document({"Q10": "Q10", "Q11": "Q10", "Q12@1900": "Q12@1900"})

    assert first_error("places", document) is None
    assert places_errors(document) == []


@pytest.mark.parametrize(
    "document",
    [
        {"places": []},
        {"places": [{"identifier": " ", "placeId": "Q10"}]},
        {"places": [{"identifier": "Q10"}]},
        {"places": [{"identifier": "Q10", "placeId": "Q10", "extra": 1}]},
    ],
    ids=["empty", "blank-identifier", "missing-target", "unknown-key"],
)
def test_schema_refuses_malformed_places(document):
    assert first_error("places", document) is not None


def test_duplicate_identifier_is_an_error():
    document = {"places": [{"identifier": "Q10", "placeId": "Q10"}] * 2}

    assert places_errors(document) == ["places lists identifier 'Q10' twice"]


@pytest.mark.parametrize(
    "places",
    [{"Q11": "Q10"}, {"Q11": "Q12", "Q12": "Q10", "Q10": "Q10"}, {"Q10": "Q11", "Q11": "Q10"}],
    ids=["missing-target", "chain", "cycle"],
)
def test_target_must_be_its_own_identifier(places):
    assert places_errors(_document(places))
