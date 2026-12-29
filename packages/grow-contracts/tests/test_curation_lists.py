import re

import pytest
from jsonschema import Draft202012Validator
from the_music_tree_grow_contracts.curation_lists import (
    COLUMN_CHOICES,
    CURATION_LISTS,
    ENTITY_ID_PATTERN,
    EXCLUSIVE_LISTS,
    PRUNING_LISTS,
    language_codes,
    validate_identity_languages,
    validate_identity_registry,
    validate_iso_3166_decision,
    validate_location_aliases,
)
from the_music_tree_grow_contracts.generate import build_curation_export_schema


def test_location_alias_columns_and_schema() -> None:
    spec = CURATION_LISTS["location_aliases"]
    assert spec.source == "geohistory"
    assert spec.key == ("alias_qid",)
    assert spec.columns == ("alias_qid", "canonical_qid", "reason")
    validator = Draft202012Validator(build_curation_export_schema()["properties"]["location_aliases"])
    row = {"alias_qid": "Q18288155", "canonical_qid": "Q15121", "reason": "Same place"}
    assert validator.is_valid([])
    assert validator.is_valid([row])
    for key in spec.columns[:2]:
        for invalid in ("LOCAL:city", "Q123@1918", "Q01", "Q0", "Q1\n", "ne:place", "abcd1234"):
            assert not validator.is_valid([{**row, key: invalid}])


def test_location_aliases_can_share_a_canonical_qid() -> None:
    assert validate_location_aliases(iter([("Q2", "Q3"), ("Q1", "Q3")])) == {"Q1": "Q3", "Q2": "Q3"}


@pytest.mark.parametrize(
    ("pairs", "message"),
    [
        ([("Q1", "Q1")], "must differ"),
        ([("Q2", "Q3"), ("Q2", "Q3")], "Duplicate location aliases: Q2"),
        ([("Q2", "Q3"), ("Q2", "Q4")], "Duplicate location aliases: Q2"),
        ([("Q1", "Q2"), ("Q2", "Q3")], "must not themselves be aliases: Q2"),
        ([("Q2", "Q1"), ("Q1", "Q2")], "must not themselves be aliases: Q1, Q2"),
        ([("LOCAL:city", "Q1")], "Location aliases must be Wikidata QIDs"),
        ([("Q1", None)], "canonical_qid must be a Wikidata QID"),
    ],
)
def test_invalid_location_aliases(pairs: list[tuple[str, object]], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_location_aliases(pairs)


def test_entity_period_splits_is_keyed_by_qid_and_start_year() -> None:
    spec = CURATION_LISTS["entity_period_splits"]

    assert spec.key == ("wikidata_id", "start_year")
    assert spec.columns == ("wikidata_id", "start_year", "end_year", "entity_kind", "reason")
    assert COLUMN_CHOICES["entity_period_splits"] == {
        "entity_kind": ("cultural_region", "macro_region", "city", "subdivision", "country")
    }


@pytest.mark.parametrize("value", ["Q33946", "Q33946@1918", "Q33946@-500", "abcd1234"])
def test_entity_id_pattern_accepts_qids_periods_and_glottocodes(value: str) -> None:
    assert re.fullmatch(ENTITY_ID_PATTERN, value)


@pytest.mark.parametrize("value", ["Q33946@0", "Q33946@", "Q33946@1918-1939", "q33946@1918"])
def test_entity_id_pattern_rejects_malformed_periods(value: str) -> None:
    assert not re.fullmatch(ENTITY_ID_PATTERN, value)


def test_iso_3166_qids_columns_and_schema() -> None:
    spec = CURATION_LISTS["iso_3166_qids"]
    assert spec.source == "geohistory"
    assert spec.key == ("code",)
    assert spec.columns == ("code", "decision", "wikidata_id", "reason")
    validator = Draft202012Validator(build_curation_export_schema()["properties"]["iso_3166_qids"])
    validator.validate(
        [
            {"code": "IT-TO", "decision": "map", "wikidata_id": "Q18288162", "reason": "Metropolitan city"},
            {"code": "ES-RI", "decision": "map", "wikidata_id": "Q12345", "reason": "Shared item"},
            {"code": "ES-LO", "decision": "map", "wikidata_id": "Q12345", "reason": "Shared item"},
            {"code": "AQ", "decision": "unmapped", "wikidata_id": "", "reason": "No item"},
        ]
    )


@pytest.mark.parametrize(
    ("list_name", "key", "columns", "optional", "row"),
    [
        (
            "song_origins",
            ("musicbrainz_recording_id",),
            ("musicbrainz_recording_id", "place_id", "decision_id", "decision_source", "reason"),
            "place_id",
            {
                "musicbrainz_recording_id": "11111111-1111-4111-8111-111111111111",
                "place_id": "Q142",
                "decision_id": "d1",
                "decision_source": "gold",
                "reason": "x",
            },
        ),
        (
            "combined_genre_targets",
            ("item_id", "place_id"),
            ("item_id", "place_id", "target_item_id", "reason"),
            "target_item_id",
            {"item_id": "Q11399", "place_id": "Q142", "target_item_id": "Q8341", "reason": "x"},
        ),
    ],
)
def test_combined_genre_lists_columns_and_schema(
    list_name: str, key: tuple[str, ...], columns: tuple[str, ...], optional: str, row: dict[str, str]
) -> None:
    spec = CURATION_LISTS[list_name]
    assert (spec.source, spec.key, spec.columns) == ("gold", key, columns)
    validator = Draft202012Validator(build_curation_export_schema()["properties"][list_name])
    validator.validate([row, {**row, optional: ""}])


def test_genre_retirement_wave_approvals_schema() -> None:
    spec = CURATION_LISTS["genre_retirement_wave_approvals"]
    assert spec.source == "gold"
    assert spec.key == ("fingerprint",)
    assert spec.columns == ("fingerprint", "reason")
    validator = Draft202012Validator(build_curation_export_schema()["properties"]["genre_retirement_wave_approvals"])
    validator.validate([{"fingerprint": "a" * 64, "reason": "Reviewed wave"}])
    for fingerprint in ("A" * 64, "a" * 63, "a" * 65, "g" * 64, "a" * 64 + "\n"):
        assert not validator.is_valid([{"fingerprint": fingerprint, "reason": "x"}])


@pytest.mark.parametrize(
    "row",
    [
        {"code": "it-to", "decision": "map", "wikidata_id": "Q1", "reason": "x"},
        {"code": "ITA", "decision": "map", "wikidata_id": "Q1", "reason": "x"},
        {"code": "IT\n", "decision": "map", "wikidata_id": "Q1", "reason": "x"},
        {"code": "IT", "decision": "maybe", "wikidata_id": "Q1", "reason": "x"},
        {"code": "IT", "decision": "map", "wikidata_id": "", "reason": "x"},
        {"code": "AQ", "decision": "unmapped", "wikidata_id": "Q1", "reason": "x"},
        {"code": "IT", "decision": "map", "wikidata_id": "Q0", "reason": "x"},
    ],
)
def test_iso_3166_qids_schema_rejects(row: dict[str, str]) -> None:
    validator = Draft202012Validator(build_curation_export_schema()["properties"]["iso_3166_qids"])
    assert not validator.is_valid([row])


@pytest.mark.parametrize(
    ("decision", "wikidata_id", "message"),
    [
        ("map", "", "Required when decision is map"),
        ("unmapped", "Q1", "Must be empty when decision is unmapped"),
    ],
)
def test_iso_3166_decision_rejects(decision: str, wikidata_id: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_iso_3166_decision(decision, wikidata_id)


def test_iso_3166_decision_accepts_shared_item_and_unmapped() -> None:
    validate_iso_3166_decision("map", "Q12345")
    validate_iso_3166_decision("unmapped", "")


def test_pruning_lists_extend_the_exclusive_lists() -> None:
    assert PRUNING_LISTS > EXCLUSIVE_LISTS
    assert CURATION_LISTS.keys() >= PRUNING_LISTS


def _period(period_id: str = "identity:franco@main", **values: str | None) -> dict[str, str | None]:
    return {
        "period_id": period_id,
        "kind": "linguistic",
        "start_year": "",
        "end_year": "",
        "overview_item_id": "",
        **values,
    }


def test_identity_registry_accepts_consecutive_periods_and_an_adopted_overview() -> None:
    validate_identity_registry(
        [
            _period("identity:franco@old", end_year="1960", overview_item_id="Q624044"),
            _period("identity:franco@new", start_year="1960"),
        ],
        [("identity:franco@old", "Q142")],
    )


@pytest.mark.parametrize(
    ("periods", "message"),
    [
        ([_period("identity:Franco@main")], "must be identity"),
        ([_period("identity:a-b@c"), _period("identity:a@b-c")], "same public id"),
        (
            [
                _period("identity:a@old", end_year="1960"),
                _period("identity:a@new", start_year="1960", kind="religious"),
            ],
            "different kinds",
        ),
        ([_period(start_year="0")], "no year 0"),
        ([_period(start_year="1960", end_year="1960")], "is empty"),
        ([_period("identity:a@old", end_year="1961"), _period("identity:a@new", start_year="1960")], "overlap"),
        ([_period("identity:a@old"), _period("identity:a@new", start_year="1960")], "overlap"),
        ([_period(overview_item_id="LOCAL:Bad")], "invalid overview_item_id"),
        ([_period(overview_item_id="LOCAL:region-france")], "generated id"),
        ([_period(overview_item_id="LOCAL:identity-a-b")], "generated id"),
        ([_period(overview_item_id="LOCAL:intersection-a-b")], "generated id"),
        (
            [_period("identity:a@main", overview_item_id="Q1"), _period("identity:b@main", overview_item_id="Q1")],
            "adopt the same overview",
        ),
    ],
)
def test_identity_registry_rejects(periods: list[dict[str, str | None]], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_identity_registry(periods, [])


def test_identity_registry_rejects_a_place_of_an_unknown_period() -> None:
    with pytest.raises(ValueError, match="unknown periods: identity:franco@other"):
        validate_identity_registry([_period()], [("identity:franco@other", "Q142")])


def test_identity_languages_require_an_explicit_list() -> None:
    schema = build_curation_export_schema()
    name = "identity_languages"
    assert name in schema["required"]
    validator = Draft202012Validator(schema["properties"][name])
    row = {"period_id": "identity:wolof@main", "language_code": "wol", "reason": "testing"}
    assert validator.is_valid([])
    assert validator.is_valid([row])
    for code in ("", "wo", "Wol", "wol\n", "wol ", "wöl"):
        assert not validator.is_valid([{**row, "language_code": code}])


def test_identity_languages_accept_known_languages_without_expanding_macrolanguages() -> None:
    a, b = "identity:community-a@main", "identity:community-b@main"
    assert len(language_codes()) == 7919
    validate_identity_languages([a, b], [(a, "ara"), (a, "zho"), (b, "ara"), (b, "wol")])
    validate_identity_languages([a], [])


def test_identity_languages_report_unknown_periods_before_unknown_codes() -> None:
    a, b = "identity:community-a@main", "identity:community-b@main"
    pairs = [(b, "fre"), (a, "ber")]
    with pytest.raises(ValueError, match=f"^Identity languages name unknown periods: {b}$"):
        validate_identity_languages([a], pairs)
    with pytest.raises(ValueError, match=r"^Identity languages name unknown ISO 639-3 codes: ber, fre$"):
        validate_identity_languages([a, b], pairs)


@pytest.mark.parametrize("code", ["Wol", "wo", "fre", "qaa", "mis", "mul", "und", "zxx"])
def test_identity_languages_reject_invalid_codes(code: str) -> None:
    period_id = "identity:wolof@main"
    with pytest.raises(ValueError, match=f"^Identity languages name unknown ISO 639-3 codes: {code}$"):
        validate_identity_languages([period_id], [(period_id, code)])
