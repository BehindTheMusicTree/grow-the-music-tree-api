import json
import logging
from types import SimpleNamespace

import pytest
from django.core.exceptions import NON_FIELD_ERRORS, SuspiciousOperation, TooManyFieldsSent
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import Http404
from rest_framework import status
from rest_framework.exceptions import (
    APIException,
    AuthenticationFailed,
    ErrorDetail,
    MethodNotAllowed,
    NotAcceptable,
    NotAuthenticated,
    NotFound,
    PermissionDenied,
    Throttled,
)
from rest_framework.exceptions import ValidationError as DrfValidationError

from the_music_tree_api_kit.view.error.ApiErrorCode import ApiErrorCodeNumeric
from the_music_tree_api_kit.view.error.ErrorResponse import ErrorResponse
from the_music_tree_api_kit.view.error.exception_handler import custom_exception_handler


def _body(response):
    return json.loads(response.content)


def test_drf_not_found_maps_to_404_and_keeps_detail():
    response = ErrorResponse.handle_exception(NotFound("Track abc is not in this playlist."))

    assert response.status_code == status.HTTP_404_NOT_FOUND
    body = _body(response)
    assert body["code"] == ApiErrorCodeNumeric.RESOURCE_NOT_FOUND
    assert body["details"] == {"message": "Track abc is not in this playlist.", "code": "not_found"}


@pytest.mark.parametrize("exception_class", [SuspiciousOperation, TooManyFieldsSent])
def test_suspicious_operation_returns_generic_bad_request(exception_class):
    response = ErrorResponse.handle_exception(exception_class("private context"))

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _body(response)["code"] == ApiErrorCodeNumeric.SECURITY_ERROR
    assert _body(response)["details"] == {"message": "Invalid request", "code": "suspicious_operation"}


def test_suspicious_operation_is_logged_on_the_kit_logger_with_traceback(caplog):
    with caplog.at_level(logging.ERROR):
        ErrorResponse.handle_exception(SuspiciousOperation("private context"))

    [record] = [r for r in caplog.records if r.name == "the_music_tree_api_kit.view.error.ErrorResponse"]
    assert record.getMessage() == "Suspicious operation: SuspiciousOperation"
    assert str(record.exc_info[1]) == "private context"


def test_django_permission_denied_without_request_returns_generic_forbidden():
    response = ErrorResponse.handle_exception(DjangoPermissionDenied("private context"))

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert _body(response)["code"] == ApiErrorCodeNumeric.AUTH_INSUFFICIENT_PERMISSIONS
    assert _body(response)["details"] == {"message": str(PermissionDenied.default_detail), "code": "permission_denied"}


@pytest.mark.parametrize(
    ("is_authenticated", "expected_status", "expected_code"),
    [
        (False, status.HTTP_401_UNAUTHORIZED, "authentication_required"),
        (True, status.HTTP_403_FORBIDDEN, "permission_denied"),
    ],
)
def test_custom_exception_handler_handles_django_permission_denied(is_authenticated, expected_status, expected_code):
    request = SimpleNamespace(user=SimpleNamespace(is_authenticated=is_authenticated))
    response = custom_exception_handler(DjangoPermissionDenied("private context"), {"request": request})

    assert response.status_code == expected_status
    assert _body(response)["details"]["code"] == expected_code
    assert "private context" not in response.content.decode()


def test_django_http404_unchanged():
    response = ErrorResponse.handle_exception(Http404("Genre missing"))

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert _body(response)["details"] == {"message": "Genre missing", "code": "not_found"}


@pytest.mark.parametrize(
    ("exception", "expected_status", "expected_api_code"),
    [
        (PermissionDenied(), status.HTTP_403_FORBIDDEN, ApiErrorCodeNumeric.AUTH_INSUFFICIENT_PERMISSIONS),
        (
            MethodNotAllowed("PATCH"),
            status.HTTP_405_METHOD_NOT_ALLOWED,
            ApiErrorCodeNumeric.VALIDATION_METHOD_NOT_ALLOWED,
        ),
    ],
)
def test_dedicated_handlers_take_precedence_over_fallback(exception, expected_status, expected_api_code):
    response = ErrorResponse.handle_exception(exception)

    assert response.status_code == expected_status
    assert _body(response)["code"] == expected_api_code


@pytest.mark.parametrize(
    ("exception", "expected_status", "expected_code"),
    [
        (Throttled(wait=5), status.HTTP_429_TOO_MANY_REQUESTS, "throttled"),
        (NotAcceptable(), status.HTTP_406_NOT_ACCEPTABLE, "not_acceptable"),
    ],
)
def test_unhandled_drf_exceptions_keep_their_status(exception, expected_status, expected_code):
    response = ErrorResponse.handle_exception(exception)

    assert response.status_code == expected_status
    body = _body(response)
    assert body["code"] == ApiErrorCodeNumeric.BUSINESS_INVALID_OPERATION
    assert body["details"] == {"message": str(exception.detail), "code": expected_code}


def test_custom_api_exception_maps_to_matching_api_code():
    class Conflict(APIException):
        status_code = status.HTTP_409_CONFLICT
        default_detail = "Already there."
        default_code = "conflict"

    response = ErrorResponse.handle_exception(Conflict())

    assert response.status_code == status.HTTP_409_CONFLICT
    body = _body(response)
    assert body["code"] == ApiErrorCodeNumeric.RESOURCE_ALREADY_EXISTS
    assert body["details"] == {"message": "Already there.", "code": "conflict"}


def test_non_api_exception_still_500():
    response = ErrorResponse.handle_exception(RuntimeError("boom"))

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert _body(response)["details"]["code"] == "internal_error"


def test_consumer_registered_api_exception_handler_wins_over_fallback():
    class ProviderDown(APIException):
        status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    handler = (
        (ProviderDown,),
        lambda exc: ErrorResponse.create_error_response(
            error_detail={"message": "down", "code": "provider_down"},
            api_error_code=ApiErrorCodeNumeric.SYSTEM_SERVICE_UNAVAILABLE,
        ),
    )
    ErrorResponse._handler_registry.append(handler)
    try:
        body = _body(ErrorResponse.handle_exception(ProviderDown()))
    finally:
        ErrorResponse._handler_registry.remove(handler)

    assert body["code"] == ApiErrorCodeNumeric.SYSTEM_SERVICE_UNAVAILABLE
    assert body["details"] == {"message": "down", "code": "provider_down"}


def test_fallback_keeps_code_given_at_raise_time():
    response = ErrorResponse.handle_exception(APIException("boom", code="custom"))

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert _body(response)["details"] == {"message": "boom", "code": "custom"}


def _with_auth_header(exception, header):
    exception.auth_header = header
    return exception


def test_authentication_failed_challenge_reports_invalid_token():
    exception = _with_auth_header(AuthenticationFailed({"detail": "Bad token.", "code": "invalid_audience"}), "Bearer")

    response = ErrorResponse.handle_exception(exception)

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert response["WWW-Authenticate"] == 'Bearer error="invalid_token", error_description="invalid_audience"'
    assert _body(response)["details"] == {"message": "Bad token.", "code": "invalid_audience"}


def test_not_authenticated_gets_bare_challenge():
    response = ErrorResponse.handle_exception(_with_auth_header(NotAuthenticated(), "Bearer"))

    assert response["WWW-Authenticate"] == "Bearer"
    assert _body(response)["details"]["code"] == "not_authenticated"


@pytest.mark.parametrize("exception", [NotAuthenticated(), AuthenticationFailed()])
def test_no_auth_header_means_no_challenge(exception):
    response = ErrorResponse.handle_exception(exception)

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert not response.has_header("WWW-Authenticate")


def test_challenge_with_realm_is_comma_separated():
    exception = _with_auth_header(
        AuthenticationFailed({"detail": "x", "code": "invalid_audience"}), 'Bearer realm="api"'
    )

    response = ErrorResponse.handle_exception(exception)

    assert (
        response["WWW-Authenticate"]
        == 'Bearer realm="api", error="invalid_token", error_description="invalid_audience"'
    )


def test_non_bearer_scheme_is_passed_through_unchanged():
    response = ErrorResponse.handle_exception(_with_auth_header(AuthenticationFailed(), 'Basic realm="api"'))

    assert response["WWW-Authenticate"] == 'Basic realm="api"'


def test_unsafe_code_characters_are_stripped_from_description():
    exception = _with_auth_header(AuthenticationFailed({"detail": "x", "code": 'bad"\r\nco de'}), "Bearer")

    response = ErrorResponse.handle_exception(exception)

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert response["WWW-Authenticate"] == 'Bearer error="invalid_token", error_description="badcode"'


def _field_errors(response):
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    body = _body(response)
    assert body["code"] == ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT
    return body["details"]["fieldErrors"]


def test_django_validation_error_field_dict_keeps_every_message_and_code():
    exception = DjangoValidationError(
        {"first_name": [DjangoValidationError("bad", code="invalid"), DjangoValidationError("long", code="max_length")]}
    )

    assert _field_errors(ErrorResponse.handle_exception(exception)) == {
        "firstName": [{"message": "bad", "code": "invalid"}, {"message": "long", "code": "max_length"}]
    }


def test_django_validation_error_plain_message_is_a_non_field_error():
    exception = DjangoValidationError("“abc” is not a valid UUID.", code="invalid")

    assert _field_errors(ErrorResponse.handle_exception(exception)) == {
        "nonFieldErrors": [{"message": "“abc” is not a valid UUID.", "code": "invalid"}]
    }


def test_django_validation_error_all_key_maps_to_non_field_errors():
    exception = DjangoValidationError({NON_FIELD_ERRORS: [DjangoValidationError("clash", code="unique_together")]})

    assert _field_errors(ErrorResponse.handle_exception(exception)) == {
        "nonFieldErrors": [{"message": "clash", "code": "unique_together"}]
    }


def test_django_validation_error_matches_drf_serializer_error_format():
    django_response = ErrorResponse.handle_exception(DjangoValidationError({"name": ["bad"]}, code="invalid"))
    drf_response = ErrorResponse.handle_exception(DrfValidationError({"name": [ErrorDetail("bad", code="invalid")]}))

    assert _body(django_response) == _body(drf_response)


def test_django_validation_error_field_named_message_stays_a_field_error():
    exception = DjangoValidationError({"message": [DjangoValidationError("too long", code="max_length")]})

    assert _field_errors(ErrorResponse.handle_exception(exception)) == {
        "message": [{"message": "too long", "code": "max_length"}]
    }


def test_django_validation_error_is_registered_for_debug_json_responses():
    assert issubclass(DjangoValidationError, ErrorResponse.get_registered_exception_types())


@pytest.mark.parametrize(
    "exception",
    [
        DjangoValidationError({"unknown_fields": [DjangoValidationError("x", code="invalid")]}),
        DrfValidationError({"unknown_fields": [ErrorDetail("x", code="invalid")]}),
    ],
)
def test_field_named_unknown_fields_is_a_regular_field_error(exception):
    assert _field_errors(ErrorResponse.handle_exception(exception)) == {
        "unknownFields": [{"message": "x", "code": "invalid"}]
    }


@pytest.mark.parametrize(
    "exception",
    [
        DjangoValidationError([]),
        DjangoValidationError({}),
        DrfValidationError({}),
        DrfValidationError([]),
        DrfValidationError({"name": []}),
    ],
)
def test_validation_error_without_messages_has_no_empty_field_errors(exception):
    response = ErrorResponse.handle_exception(exception)

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    details = _body(response)["details"]
    assert details["code"] == "invalid_input"
    assert "fieldErrors" not in details
