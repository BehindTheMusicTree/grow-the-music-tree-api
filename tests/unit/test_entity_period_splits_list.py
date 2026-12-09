import pytest

from grow.curation.rows import InvalidRow, parse_row

LIST = "entity_period_splits"


def _row(**overrides):
    return {
        "wikidata_id": "Q33946",
        "start_year": "1918",
        "end_year": "1939",
        "entity_kind": "country",
        "reason": "r",
        **overrides,
    }


def test_valid_period_keys_on_the_qid_and_start_year():
    parsed = parse_row(LIST, _row())

    assert parsed.key == "Q33946\t1918"


def test_padded_start_year_is_stored_trimmed_so_it_keys_the_same_period():
    assert parse_row(LIST, _row(start_year=" 1918 ")).key == parse_row(LIST, _row()).key


@pytest.mark.parametrize("column", ["start_year", "end_year"])
def test_year_zero_is_rejected_because_it_has_no_period_id(column):
    with pytest.raises(InvalidRow) as error:
        parse_row(LIST, _row(**{column: "0"}))

    assert column in error.value.errors


def test_end_year_must_follow_start_year():
    with pytest.raises(InvalidRow) as error:
        parse_row(LIST, _row(start_year="1945", end_year="1945"))

    assert "end_year" in error.value.errors
