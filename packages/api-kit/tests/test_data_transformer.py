from collections import OrderedDict

import pytest
from django.http import QueryDict

from the_music_tree_api_kit.utils import data_transformer as dt


def test_remove_substrings_from_string():
    assert dt.remove_substrings_from_string("a-b_c-d", ["-", "_"]) == "abcd"


def test_convert_data_to_dict_from_querydict_dict_and_mapping():
    assert dt.convert_data_to_dict(QueryDict("a=1&a=2&b=3")) == {"a": "2", "b": "3"}
    plain = {"a": 1}
    assert dt.convert_data_to_dict(plain) is plain
    assert dt.convert_data_to_dict(OrderedDict(a=1)) == {"a": 1}


@pytest.mark.parametrize(
    ("snake", "camel"),
    [("name", "name"), ("play_count", "playCount"), ("is_full_text_match", "isFullTextMatch")],
)
def test_to_camel_case(snake, camel):
    assert dt.to_camel_case(snake) == camel


@pytest.mark.parametrize(
    ("camel", "snake"),
    [
        ("name", "name"),
        ("playCount", "play_count"),
        ("HTTPResponseCode", "http_response_code"),
        ("page2Size", "page2_size"),
    ],
)
def test_to_snake_case(camel, snake):
    assert dt.to_snake_case(camel) == snake


def test_to_dict_passes_mappings_and_strings_through_and_converts_pairs():
    query_dict = QueryDict("a=1")
    assert dt.to_dict(query_dict) is query_dict
    assert dt.to_dict("raw") == "raw"
    assert dt.to_dict([("a", 1)]) == {"a": 1}


def test_dict_to_snake_case():
    assert dt.dict_to_snake_case("raw") == "raw"
    assert dt.dict_to_snake_case({"playCount": 1, "name": "x"}) == {"play_count": 1, "name": "x"}
    assert dt.dict_to_snake_case([("pageSize", 3)]) == {"page_size": 3}


def test_get_copy_of_dict_including_only_specified_keys():
    assert dt.get_copy_of_dict_including_only_specified_keys({"a": 1, "b": 2}, ["a", "missing"]) == {"a": 1}


def test_remove_none_or_empty_key_from_dict():
    assert dt.remove_none_or_empty_key_from_dict({"a": None, "b": "", "c": 0, "d": "x"}) == {"c": 0, "d": "x"}


def test_update_dict_converting_empty_string_to_none():
    data = {"a": "", "b": "x"}
    dt.update_dict_converting_empty_string_to_none(data)
    assert data == {"a": None, "b": "x"}


@pytest.mark.parametrize(("value", "expected"), [("4", 4), ("", None), (None, None)])
def test_update_dict_converting_str_to_int_value_if_set(value, expected):
    data = {"rating": value}
    dt.update_dict_converting_str_to_int_value_if_set("rating", data)
    assert data == {"rating": expected}


def test_update_dict_converting_str_to_int_value_ignores_missing_key():
    data: dict = {}
    dt.update_dict_converting_str_to_int_value_if_set("rating", data)
    assert data == {}


def test_override_dict1_with_dict2_values_for_each_key_in_dict2():
    dict1 = {"a": 1, "b": 2, "c": 3}
    dt.override_dict1_with_dict2_values_for_each_key_in_dict2(dict1, {"a": "", "b": 20}, ["a", "b", "c"])
    assert dict1 == {"a": None, "b": 20, "c": 3}


def test_merge_two_dicts():
    assert dt.merge_two_dicts({"a": 1}, {"b": 2}) == {"a": 1, "b": 2}


def test_replace_none_with_empty_string():
    assert dt.replace_none_with_empty_string(a=None, b=0) == {"a": "", "b": 0}


@pytest.mark.parametrize(
    ("str_dict", "expected"),
    [({"k": ["x", "y"]}, "x"), ({"k": []}, None), ({"k": "v"}, "v"), ({}, None)],
)
def test_get_first_value_str_if_exists_in_str_dict_or_none(str_dict, expected):
    assert dt.get_first_value_str_if_exists_in_str_dict_or_none(str_dict, "k") == expected


@pytest.mark.parametrize(
    ("str_dict", "expected"),
    [
        ({"k": ["3", "4"]}, 3),
        ({"k": []}, None),
        ({"k": 7}, 7),
        ({"k": "  "}, None),
        ({"k": "abc"}, None),
        ({}, None),
    ],
)
def test_get_first_value_int_if_exists_in_str_dict_or_none(str_dict, expected):
    assert dt.get_first_value_int_if_exists_in_str_dict_or_none(str_dict, "k") == expected
