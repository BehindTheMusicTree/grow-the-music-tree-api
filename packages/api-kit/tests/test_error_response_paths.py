import json

import pytest
from django.core.exceptions import DisallowedHost
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from django.http import Http404
from rest_framework.exceptions import ErrorDetail, ParseError, UnsupportedMediaType, ValidationError

from the_music_tree_api_kit.view.error.ErrorResponse import ErrorResponse, _field_name_for_error_response
from the_music_tree_api_kit.view.error.ErrorResponseFields import ErrorResponseFields


def _body(response):
    return json.loads(response.content)


def test_field_name_strips_app_metadata_prefix():
    assert _field_name_for_error_response("app_metadata_key.some_field") == "someField"
    assert _field_name_for_error_response("plain_field") == "plainField"


def test_registered_exception_types_follow_registration():
    class _Custom(Exception):
        pass

    before = ErrorResponse._handler_registry[:]
    try:
        ErrorResponse.register_handler(_Custom, lambda exc: None)
        assert _Custom in ErrorResponse.get_registered_exception_types()
    finally:
        ErrorResponse._handler_registry[:] = before


@pytest.mark.parametrize(
    ("error", "message"),
    [
        ('[{"message": "m", "code": "c"}]', "m"),
        ('{"message": "m", "code": "c"}', "m"),
        ("[not json", "[not json"),
        ({"message": "m", "code": "c"}, "m"),
        ({"message": "only"}, "only"),
        (42, "42"),
    ],
)
def test_parse_error_message_formats(error, message):
    parsed_message, code = ErrorResponse._parse_error_message_from_various_error_formats(error)
    assert parsed_message == message
    assert code


def test_format_from_drf_validation_error_detail_wraps_scalars_and_lists():
    formatted = ErrorResponse._format_from_drf_validation_error_detail(
        {"first_field": "oops", "second_field": [{"message": "m", "code": "c"}]}
    )
    errors = formatted[ErrorResponseFields.FIELD_ERRORS]
    assert errors["firstField"][0]["message"] == "oops"
    assert errors["secondField"] == [{"message": "m", "code": "c"}]


def test_integrity_error_maps_to_500():
    response = ErrorResponse.handle_exception(IntegrityError("dup"))
    assert response.status_code == 500


def test_unsupported_media_type_maps_to_415():
    response = ErrorResponse.handle_exception(UnsupportedMediaType("text/xml"))
    assert response.status_code == 415
    assert _body(response)["details"]["code"] == "unsupported_media_type"


@pytest.mark.parametrize("detail", ["Bad JSON", None])
def test_parse_error_maps_to_400(detail):
    exc = ParseError(detail) if detail else ParseError()
    response = ErrorResponse.handle_exception(exc)
    assert response.status_code == 400
    assert _body(response)["details"]["message"]


def test_parse_error_with_dict_detail():
    exc = ParseError()
    exc.detail = {"detail": "dict message", "code": "custom"}
    body = _body(ErrorResponse.handle_exception(exc))
    assert body["details"] == {"message": "dict message", "code": "custom"}


def test_unhandled_exception_maps_to_500():
    response = ErrorResponse.handle_exception(RuntimeError("boom"))
    assert response.status_code == 500
    assert _body(response)["details"]["code"] == "internal_error"


@pytest.mark.parametrize("exc", [RuntimeError("secret detail"), IntegrityError("secret detail")])
def test_server_errors_log_the_traceback_without_disclosing_it(exc, caplog):
    response = ErrorResponse.handle_exception(exc)
    assert response.status_code == 500
    assert b"secret detail" not in response.content
    [record] = caplog.records
    assert record.levelname == "ERROR"
    assert record.exc_info[1] is exc


@pytest.mark.parametrize("exc", [Http404(), DisallowedHost("bad host"), ValidationError("bad"), ParseError()])
def test_client_errors_are_not_logged(exc, caplog):
    assert ErrorResponse.handle_exception(exc).status_code < 500
    assert not caplog.records


def test_disallowed_host_maps_to_400():
    response = ErrorResponse.handle_exception(DisallowedHost("bad host"))
    assert response.status_code == 400
    assert _body(response)["details"] == {"message": "Invalid host header", "code": "disallowed_host"}


@pytest.mark.parametrize(
    "exc",
    [
        ValidationError(["one", "two"]),
        ValidationError({"field_a": ["required"], "field_b": "nope"}),
        ValidationError("single"),
    ],
)
def test_drf_validation_errors_map_to_400(exc):
    response = ErrorResponse.handle_exception(exc)
    assert response.status_code == 400
    body = _body(response)
    assert body["success"] is False
    assert body["details"]


@pytest.mark.parametrize(
    "exc",
    [
        DjangoValidationError({"field_a": ["bad"]}),
        DjangoValidationError("simple message"),
        DjangoValidationError(["a", "b"]),
    ],
)
def test_django_validation_errors_are_handled_as_field_errors(exc):
    response = ErrorResponse.handle_exception(exc)
    assert response.status_code == 400
    assert _body(response)["details"]["fieldErrors"]
