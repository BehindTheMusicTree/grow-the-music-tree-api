import json

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.http import QueryDict
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_api_kit.exception.validation.FieldValidationErrorCode import FieldValidationErrorCode
from the_music_tree_api_kit.serializer.AppInputSerializer import AppInputSerializer
from the_music_tree_api_kit.serializer.PutSerializer import PutSerializer


class TrackInputSerializer(AppInputSerializer):
    title = serializers.CharField()
    rating = serializers.IntegerField(required=False)
    tags = serializers.ListField(child=serializers.CharField(), required=False)


def _json_request(body, method="post"):
    raw = body if isinstance(body, str) else json.dumps(body)
    return Request(getattr(APIRequestFactory(), method)("/", data=raw, content_type="application/json"))


def _multipart_request(data=None, **extra):
    return Request(APIRequestFactory().post("/", data=data or {"title": "x"}, format="multipart", **extra))


def _validate(serializer_class, data, request=None):
    context = {"request": request} if request is not None else {}
    return serializer_class(context=context).run_validation(data)


def _error(exc_info):
    exception = exc_info.value
    return exception.field, exception.errors[exception.field]["code"]


def test_valid_json_input():
    assert _validate(TrackInputSerializer, {"title": "a", "rating": "3", "tags": ["x"]}, _json_request({})) == {
        "title": "a",
        "rating": 3,
        "tags": ["x"],
    }


def test_null_data_is_a_programming_error():
    with pytest.raises(ImproperlyConfigured):
        _validate(TrackInputSerializer, None)


def test_missing_required_field():
    with pytest.raises(AppValidationException) as exc_info:
        _validate(TrackInputSerializer, {"rating": 1})

    assert _error(exc_info) == ("title", FieldValidationErrorCode.REQUIRED)


def test_plain_drf_field_error_is_converted():
    with pytest.raises(AppValidationException) as exc_info:
        _validate(TrackInputSerializer, {"title": "a", "rating": "nope"})

    field, code = _error(exc_info)
    assert (field, code) == ("rating", FieldValidationErrorCode.DEFAULT)
    assert exc_info.value.errors["rating"]["message"] == "A valid integer is required."


def test_explicit_null_on_non_nullable_field_maps_to_default_code():
    with pytest.raises(AppValidationException) as exc_info:
        _validate(TrackInputSerializer, {"title": None})

    assert _error(exc_info) == ("title", FieldValidationErrorCode.DEFAULT)


def test_multiple_unknown_fields_are_reported_together():
    with pytest.raises(AppValidationException) as exc_info:
        _validate(TrackInputSerializer, {"title": "a", "foo": 1, "bar": 2})

    assert _error(exc_info) == ("foo, bar", FieldValidationErrorCode.UNKNOWN)


def test_array_suffix_is_unknown_for_json():
    with pytest.raises(AppValidationException) as exc_info:
        _validate(TrackInputSerializer, {"title": "a", "tags[]": ["x"]}, _json_request({}))

    assert _error(exc_info) == ("tags[]", FieldValidationErrorCode.UNKNOWN)


@pytest.mark.parametrize(
    ("body", "expected_field"),
    [
        ('{"title": "a", "title": "b"}', "title"),
        ('{"title": "a", "title": "b", "rating": 1, "rating": 2}', "title, rating"),
    ],
)
def test_duplicate_json_keys_are_rejected(body, expected_field):
    with pytest.raises(AppValidationException) as exc_info:
        _validate(TrackInputSerializer, {"title": "b"}, _json_request(body))

    assert _error(exc_info) == (expected_field, FieldValidationErrorCode.DUPLICATE)


def test_raw_body_is_cached_on_request():
    request = _json_request({"title": "a"})

    _validate(TrackInputSerializer, {"title": "a"}, request)

    assert request._raw_body == b'{"title": "a"}'


def test_multipart_list_field_without_suffix_is_malformed():
    with pytest.raises(AppValidationException) as exc_info:
        _validate(TrackInputSerializer, {"title": "a", "tags": ["x"]}, _multipart_request())

    assert _error(exc_info) == ("tags", FieldValidationErrorCode.LIST_MALFORMED)


def test_multipart_querydict_is_normalized():
    data = QueryDict("title=a&rating=4&tags[]=x&tags[]=y")

    assert _validate(TrackInputSerializer, data, _multipart_request()) == {
        "title": "a",
        "rating": 4,
        "tags": ["x", "y"],
    }


def test_multipart_plain_dict_is_normalized():
    data = {"title": ["a"], "rating": [], "tags[]": "x"}

    class NullableRating(TrackInputSerializer):
        rating = serializers.IntegerField(required=False, allow_null=True)

    assert _validate(NullableRating, data, _multipart_request()) == {"title": "a", "rating": None, "tags": ["x"]}


def test_multipart_multiple_values_for_scalar_field_fail_validation():
    with pytest.raises(AppValidationException) as exc_info:
        _validate(TrackInputSerializer, {"title": "a", "rating": ["1", "2"]}, _multipart_request())

    assert exc_info.value.field == "rating"


def test_list_field_error_is_reported_on_suffixed_name():
    class IntTags(AppInputSerializer):
        tags = serializers.ListField(child=serializers.IntegerField())

    with pytest.raises(AppValidationException) as exc_info:
        _validate(IntTags, QueryDict("tags[]=x"), _multipart_request())

    assert exc_info.value.field == "tags[]"
    assert "tags[]" in exc_info.value.errors


@pytest.mark.parametrize("as_querydict", [True, False])
def test_test_client_empty_list_placeholder_is_restored(as_querydict):
    class RequiredTags(AppInputSerializer):
        title = serializers.CharField()
        tags = serializers.ListField(child=serializers.CharField(), allow_empty=True)

    data = QueryDict("title=a&tags[]=") if as_querydict else {"title": "a", "tags[]": [""]}
    request = _multipart_request(HTTP_X_TEST_CLIENT="true")

    assert _validate(RequiredTags, data, request) == {"title": "a", "tags": []}


class ObjectRuleSerializer(AppInputSerializer):
    title = serializers.CharField()

    def validate(self, attrs):
        if attrs["title"] == "drf":
            raise serializers.ValidationError("Title rejected.")
        if attrs["title"] == "app":
            raise AppValidationException(
                field_name="title", message="App rejected.", field_validation_error_code=FieldValidationErrorCode.BLANK
            )
        return attrs


def test_object_level_drf_error_is_converted():
    with pytest.raises(AppValidationException) as exc_info:
        _validate(ObjectRuleSerializer, {"title": "drf"})

    assert exc_info.value.field == AppValidationException.DEFAULT_FIELD
    assert exc_info.value.message == "Title rejected."


def test_object_level_app_error_is_kept():
    with pytest.raises(AppValidationException) as exc_info:
        _validate(ObjectRuleSerializer, {"title": "app"})

    assert _error(exc_info) == ("title", FieldValidationErrorCode.BLANK)


def test_non_dict_data_goes_through_to_internal_value():
    with pytest.raises(AppValidationException) as exc_info:
        _validate(TrackInputSerializer, ["not", "a", "dict"])

    assert exc_info.value.field_validation_error_code == FieldValidationErrorCode.FORMAT_INVALID


class TrackPutSerializer(PutSerializer):
    title = serializers.CharField(required=False)


def test_put_serializer_accepts_partial_update():
    assert _validate(TrackPutSerializer, {"title": "a"}, _json_request({"title": "a"}, method="put")) == {"title": "a"}


def test_put_serializer_rejects_empty_update():
    with pytest.raises(AppValidationException) as exc_info:
        _validate(TrackPutSerializer, {}, _json_request({}, method="put"))

    assert _error(exc_info) == ("request", FieldValidationErrorCode.NO_UPDATES)


@pytest.mark.parametrize("request_factory", [lambda: None, lambda: _json_request({"title": "a"})])
def test_put_serializer_requires_a_put_request(request_factory):
    with pytest.raises(ImproperlyConfigured):
        _validate(TrackPutSerializer, {"title": "a"}, request_factory())
