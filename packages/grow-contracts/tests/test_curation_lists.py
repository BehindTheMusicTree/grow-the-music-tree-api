import re

import pytest
from the_music_tree_grow_contracts.curation_lists import (
    COLUMN_CHOICES,
    CURATION_LISTS,
    ENTITY_ID_PATTERN,
)


def test_entity_period_splits_is_keyed_by_qid_and_start_year() -> None:
    spec = CURATION_LISTS["entity_period_splits"]

    assert spec.key == ("wikidata_id", "start_year")
    assert spec.columns == ("wikidata_id", "start_year", "end_year", "entity_kind", "reason")
    assert COLUMN_CHOICES["entity_period_splits"] == {
        "entity_kind": ("cultural_region", "macro_region", "city", "admin_unit", "country")
    }


@pytest.mark.parametrize("value", ["Q33946", "Q33946@1918", "Q33946@-500", "abcd1234"])
def test_entity_id_pattern_accepts_qids_periods_and_glottocodes(value: str) -> None:
    assert re.fullmatch(ENTITY_ID_PATTERN, value)


@pytest.mark.parametrize("value", ["Q33946@0", "Q33946@", "Q33946@1918-1939", "q33946@1918"])
def test_entity_id_pattern_rejects_malformed_periods(value: str) -> None:
    assert not re.fullmatch(ENTITY_ID_PATTERN, value)
