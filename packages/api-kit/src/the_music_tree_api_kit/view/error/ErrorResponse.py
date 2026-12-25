import logging
import re
from typing import Any

from django.core.exceptions import NON_FIELD_ERRORS, DisallowedHost, SuspiciousOperation
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from django.http import Http404, JsonResponse
from rest_framework import status
from rest_framework.exceptions import (
    APIException,
    AuthenticationFailed,
    MethodNotAllowed,
    NotAuthenticated,
    NotFound,
    ParseError,
    PermissionDenied,
    UnsupportedMediaType,
)
from rest_framework.exceptions import ErrorDetail as DRFErrorDetail
from rest_framework.exceptions import ValidationError as DrfValidationError
from rest_framework.serializers import as_serializer_error
from rest_framework.settings import api_settings

from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_api_kit.exception.validation.FieldValidationErrorCode import FieldValidationErrorCode
from the_music_tree_api_kit.utils.data_transformer import to_camel_case
from the_music_tree_api_kit.view.error.ApiErrorCode import ApiErrorCodeNumeric

_APP_METADATA_KEY_PREFIX = "app_metadata_key."

logger = logging.getLogger(__name__)


def _field_name_for_error_response(field: Any) -> str:
    """Return camelCase wire field name for error response (strip app_metadata_key. prefix if present)."""
    s = getattr(field, "value", field) if not isinstance(field, str) else str(field)
    if s.startswith(_APP_METADATA_KEY_PREFIX):
        s = s[len(_APP_METADATA_KEY_PREFIX) :]
    return to_camel_case(s)


from the_music_tree_api_kit.view.error.DrfValidationErrorResponseDetail import DrfValidationErrorResponseDetail
from the_music_tree_api_kit.view.error.ErrorResponseFields import ErrorResponseFields


class ErrorResponse:
    _handler_registry: list[tuple[tuple[type[Exception], ...], Any]] = []

    @classmethod
    def register_handler(cls, exception_types, handler_fn) -> None:
        if not isinstance(exception_types, tuple):
            exception_types = (exception_types,)
        cls._handler_registry.append((exception_types, handler_fn))

    @classmethod
    def get_registered_exception_types(cls) -> tuple[type[Exception], ...]:
        return tuple(exc_type for exception_types, _ in cls._handler_registry for exc_type in exception_types)

    @staticmethod
    def create_error_response(
        error_detail,
        api_error_code: ApiErrorCodeNumeric = ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT,
        http_status: int | None = None,
    ) -> JsonResponse:
        if http_status is None:
            http_status = ErrorResponseFields.ERROR_TO_HTTP_STATUS.get(api_error_code, status.HTTP_400_BAD_REQUEST)
        status_message = ErrorResponseFields.STATUS_MESSAGES.get(http_status, "An error occurred")

        response_data = {
            "code": api_error_code,
            "message": status_message,
            ErrorResponseFields.SUCCESS: False,
            ErrorResponseFields.DETAILS: error_detail,
        }

        return JsonResponse(data=response_data, status=http_status, safe=False)

    @staticmethod
    def _parse_error_message_from_various_error_formats(error: Any) -> tuple[str, str]:
        if isinstance(error, str):
            # Try to parse if it looks like a serialized list/dict
            if error.startswith("[") or error.startswith("{"):
                try:
                    import json

                    parsed = json.loads(error.replace("'", '"'))
                    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                        return parsed[0]["message"], parsed[0]["code"]
                    if isinstance(parsed, dict):
                        return parsed["message"], parsed["code"]
                except:
                    pass
            return error, FieldValidationErrorCode.DEFAULT
        if isinstance(error, dict):
            if "message" in error and "code" in error:
                return error["message"], error["code"]
            return str(error.get("message", error)), error.get(
                "code", ErrorResponseFields.DefaultFieldValidationValues.NonDbIntegrityError.CODE
            )
        return str(error), ErrorResponseFields.DefaultFieldValidationValues.NonDbIntegrityError.CODE

    @staticmethod
    def _format_from_drf_validation_error_detail(error_detail: dict[str, Any]) -> dict[str, Any]:
        formatted_errors = {}
        for field, errors in error_detail.items():
            if not isinstance(errors, (list, tuple)):
                errors = [errors]

            camel_case_field = to_camel_case(field)
            field_errors = []
            for error in errors:
                message, code = ErrorResponse._parse_error_message_from_various_error_formats(error)
                field_errors.append({"message": message, "code": code})

            formatted_errors[camel_case_field] = field_errors

        # No message at all: a "fieldErrors" object with nothing in it would tell the client nothing.
        if not any(formatted_errors.values()):
            return {
                "message": ErrorResponseFields.MESSAGES[ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT],
                "code": "invalid_input",
            }
        return {
            "message": ErrorResponseFields.MESSAGES[ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT],
            ErrorResponseFields.FIELD_ERRORS: formatted_errors,
        }

    @staticmethod
    def _from_authentication_exception(exception: NotAuthenticated | AuthenticationFailed) -> JsonResponse:
        try:
            detail = exception.detail
            message = detail["detail"] if isinstance(detail, dict) and "detail" in detail else exception.default_detail
            code = detail["code"] if isinstance(detail, dict) and "code" in detail else exception.default_code
        except AttributeError, TypeError:
            message = getattr(exception, "default_detail", str(exception))
            code = getattr(exception, "default_code", "authentication_failed")
        api_error_code = (
            ApiErrorCodeNumeric.AUTH_NOT_AUTHENTICATED
            if code == "authentication_required"
            else ApiErrorCodeNumeric.AUTH_INVALID_CREDENTIALS
        )
        response = ErrorResponse.create_error_response(
            error_detail={"message": message, "code": code}, api_error_code=api_error_code
        )
        challenge = getattr(exception, "auth_header", None)
        if challenge:
            # RFC 6750 §3: a rejected presented bearer token must say so; a missing one gets the bare challenge.
            if isinstance(exception, AuthenticationFailed) and challenge.split(" ", 1)[0].lower() == "bearer":
                separator = ", " if " " in challenge else " "
                description = re.sub(r"[^A-Za-z0-9_.-]", "", str(code))
                challenge = f'{challenge}{separator}error="invalid_token"'
                if description:
                    challenge += f', error_description="{description}"'
            response["WWW-Authenticate"] = challenge
        return response

    @staticmethod
    def _from_unhandled_integrity_error(exception: IntegrityError) -> JsonResponse:
        logger.error("Unhandled integrity error", exc_info=exception)
        error_detail: dict[str, Any] = {
            "message": ErrorResponseFields.DefaultFieldValidationValues.DbIntegrityError.MESSAGE,
            "code": ErrorResponseFields.DefaultFieldValidationValues.DbIntegrityError.CODE,
        }
        return ErrorResponse.create_error_response(
            error_detail=error_detail, api_error_code=ApiErrorCodeNumeric.SYSTEM_INTERNAL_ERROR
        )

    @staticmethod
    def _from_unsupported_media_type_exception(exception: UnsupportedMediaType) -> JsonResponse:
        try:
            detail = exception.detail
            message = detail["detail"] if isinstance(detail, dict) and "detail" in detail else exception.default_detail
        except AttributeError, TypeError:
            message = getattr(exception, "default_detail", str(exception))
        return ErrorResponse.create_error_response(
            error_detail={"message": message, "code": "unsupported_media_type"},
            api_error_code=ApiErrorCodeNumeric.VALIDATION_UNSUPPORTED_MEDIA_TYPE,
        )

    @staticmethod
    def _from_content_type_exception(exception: ParseError) -> JsonResponse:
        # Try to access detail first (where the actual message is stored for ParseError created with string)
        # But handle Python 3.14 compatibility issues
        message = None
        code = getattr(exception, "default_code", "parse_error")

        try:
            detail = exception.detail
            if isinstance(detail, str):
                message = detail
            elif isinstance(detail, dict):
                message = detail.get("detail", None)
                code = detail.get("code", code)
        except AttributeError, TypeError:
            # Python 3.14 compatibility: detail access failed, try alternatives
            pass

        # If we couldn't get message from detail, try other methods
        if not message:
            # Check if default_detail is different from the default DRF ParseError message
            try:
                default_detail = exception.default_detail
                if default_detail and default_detail != "Malformed request.":
                    message = default_detail
                # Try to get from exception args (ParseError("message") stores it there)
                elif hasattr(exception, "args") and exception.args:
                    message = str(exception.args[0]) if exception.args[0] else None
            except AttributeError, TypeError:
                pass

        # Last resort: try stringification
        if not message:
            try:
                exc_str = str(exception)
                if exc_str and exc_str != f"<{type(exception).__name__} instance>":
                    message = exc_str
            except Exception:
                pass

        # Final fallback
        if not message:
            message = "Invalid input"

        return ErrorResponse.create_error_response(
            error_detail={"message": message, "code": code}, api_error_code=ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT
        )

    @staticmethod
    def _from_unhandled_exception(exception: Exception) -> JsonResponse:
        logger.error("Unhandled exception", exc_info=exception)
        error_detail: dict[str, Any] = {"message": "An internal error occurred", "code": "internal_error"}
        return ErrorResponse.create_error_response(
            error_detail=error_detail, api_error_code=ApiErrorCodeNumeric.SYSTEM_INTERNAL_ERROR
        )

    @staticmethod
    def _from_validation_error(
        exception: AppValidationException | DrfValidationError,
    ) -> JsonResponse:
        """
        Custom validation error that maintains a consistent structure through DRF's middleware.

        This error always includes:
        - Field name (both in error detail and as dict key)
        - Error type marker (to identify our errors after DRF processing)
        - Message and code

        Args:
            exception: AppValidationException or DrfValidationError (a DjangoValidationError goes
                through _from_django_validation_error, which produces the DrfValidationError field format)

        Returns:
            JsonResponse with one of these formats:

            1. For AppValidationException:
            {
                "code": 2001,
                "message": "Bad Request",
                "success": false,
                "details": {
                    "message": "One or more fields contain invalid data...",
                    "code": "invalid_input",
                    "fieldErrors": {
                        "fieldName": [{
                            "message": "Error message",
                            "code": "error_code"
                        }]
                    }
                }
            }

            2. For DrfValidationError with field errors:
            {
                "code": 2001,
                "message": "Bad Request",
                "success": false,
                "details": {
                    "message": "One or more fields contain invalid data...",
                    "fieldErrors": {
                        "fieldName": [{
                            "message": "Error message",
                            "code": "validation_error"
                        }]
                    }
                }
            }

            3. For generic validation error:
            {
                "code": 2001,
                "message": "Bad Request",
                "success": false,
                "details": {
                    "message": "Error message",
                    "code": "validation_invalid_input"
                }
            }
        """
        if isinstance(exception, AppValidationException):
            formatted_error = {
                "message": ErrorResponseFields.MESSAGES[ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT],
                "code": "invalid_input",
                ErrorResponseFields.FIELD_ERRORS: {
                    _field_name_for_error_response(field): [
                        {"message": error_detail["message"], "code": error_detail["code"]}
                    ]
                    for field, error_detail in exception.errors.items()
                },
            }
            return ErrorResponse.create_error_response(
                error_detail=formatted_error, api_error_code=ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT
            )
        if isinstance(exception, DrfValidationError):
            try:
                error_detail = DrfValidationErrorResponseDetail.convert_error_detail_to_dict(exception.detail)
            except AttributeError, TypeError:
                error_detail = {
                    "message": getattr(exception, "default_detail", str(exception)),
                    "code": "validation_error",
                }

            # If it's already a dict with a message, use it directly
            if isinstance(error_detail, dict) and "message" in error_detail:
                return ErrorResponse.create_error_response(
                    error_detail=error_detail, api_error_code=ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT
                )

            # If it's a dict with field errors
            if isinstance(error_detail, dict):
                formatted_error = ErrorResponse._format_from_drf_validation_error_detail(error_detail)
                return ErrorResponse.create_error_response(
                    error_detail=formatted_error, api_error_code=ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT
                )

            if not error_detail:
                return ErrorResponse.create_error_response(
                    ErrorResponse._format_from_drf_validation_error_detail({}),
                    ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT,
                )

            # For any other case, wrap it in a standard format
            return ErrorResponse.create_error_response(
                {
                    "message": ErrorResponseFields.MESSAGES[ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT],
                    "code": "invalid_input",
                    ErrorResponseFields.FIELD_ERRORS: error_detail
                    if isinstance(error_detail, dict)
                    else {ErrorResponseFields.DETAILS: error_detail},
                },
                ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT,
            )

        # Generic validation error
        error_detail = {"message": str(exception), "code": ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT.name.lower()}
        return ErrorResponse.create_error_response(
            error_detail=error_detail, api_error_code=ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT
        )

    @staticmethod
    def _from_method_not_allowed_exception(exception: MethodNotAllowed) -> JsonResponse:
        try:
            detail = exception.detail
            message = (
                str(detail)
                if isinstance(detail, DRFErrorDetail)
                else detail["detail"]
                if isinstance(detail, dict) and "detail" in detail
                else exception.default_detail
            )
        except AttributeError, TypeError:
            message = getattr(exception, "default_detail", str(exception))
        return ErrorResponse.create_error_response(
            error_detail={"message": message, "code": "method_not_allowed"},
            api_error_code=ApiErrorCodeNumeric.VALIDATION_METHOD_NOT_ALLOWED,
        )

    @staticmethod
    def _from_http_404_exception(exception: Http404) -> JsonResponse:
        try:
            message = str(exception) or "Resource not found"
        except Exception:
            message = "Resource not found"
        return ErrorResponse.create_error_response(
            error_detail={"message": message, "code": "not_found"},
            api_error_code=ApiErrorCodeNumeric.RESOURCE_NOT_FOUND,
        )

    @staticmethod
    def _from_permission_denied_exception(exception: PermissionDenied | DjangoPermissionDenied) -> JsonResponse:
        if isinstance(exception, DjangoPermissionDenied):
            exception = PermissionDenied()
        try:
            detail = exception.detail
            message = detail["detail"] if isinstance(detail, dict) and "detail" in detail else exception.default_detail
        except AttributeError, TypeError:
            try:
                message = getattr(exception, "default_detail", None)
                if message is None:
                    try:
                        message = str(exception)
                    except Exception:
                        message = "Permission denied"
            except Exception:
                message = "Permission denied"
        return ErrorResponse.create_error_response(
            error_detail={"message": message, "code": "permission_denied"},
            api_error_code=ApiErrorCodeNumeric.AUTH_INSUFFICIENT_PERMISSIONS,
        )

    @staticmethod
    def _from_api_exception(exception: APIException) -> JsonResponse:
        """Fallback for DRF APIExceptions without a dedicated handler (e.g. Throttled, NotAcceptable, custom
        subclasses): keep the exception's own status_code instead of collapsing it into a 500."""
        detail = exception.detail
        message = str(detail) if isinstance(detail, str) else str(exception.default_detail)
        http_status = exception.status_code
        api_error_code = next(
            (
                code
                for code, code_status in ErrorResponseFields.ERROR_TO_HTTP_STATUS.items()
                if code_status == http_status
            ),
            ApiErrorCodeNumeric.SYSTEM_INTERNAL_ERROR
            if http_status >= status.HTTP_500_INTERNAL_SERVER_ERROR
            else ApiErrorCodeNumeric.BUSINESS_INVALID_OPERATION,
        )
        return ErrorResponse.create_error_response(
            error_detail={"message": message, "code": getattr(detail, "code", None) or exception.default_code},
            api_error_code=api_error_code,
            http_status=http_status,
        )

    @staticmethod
    def _from_disallowed_host_exception(exception: DisallowedHost) -> JsonResponse:
        return ErrorResponse.create_error_response(
            error_detail={"message": "Invalid host header", "code": "disallowed_host"},
            api_error_code=ApiErrorCodeNumeric.SECURITY_ERROR,
        )

    @staticmethod
    def _from_suspicious_operation(exception: SuspiciousOperation) -> JsonResponse:
        # Django logs these under django.security.<Class> only when it handles the exception itself; this handler
        # consumes it, so the log line is kept here, with the traceback, while the response stays generic.
        logging.getLogger(f"django.security.{type(exception).__name__}").error(str(exception), exc_info=exception)
        return ErrorResponse.create_error_response(
            error_detail={"message": "Invalid request", "code": "suspicious_operation"},
            api_error_code=ApiErrorCodeNumeric.SECURITY_ERROR,
        )

    @staticmethod
    def _from_django_validation_error(exception: DjangoValidationError) -> JsonResponse:
        # Same contract as serializer errors: every message with its code, and Django's NON_FIELD_ERRORS
        # key ("__all__") under DRF's non-field key, which as_serializer_error leaves untouched. Formatted
        # per field directly: the DRF path's top-level "message" shortcut would swallow a field of that name.
        detail = as_serializer_error(exception)
        if NON_FIELD_ERRORS in detail:
            detail[api_settings.NON_FIELD_ERRORS_KEY] = detail.pop(NON_FIELD_ERRORS)
        return ErrorResponse.create_error_response(
            error_detail=ErrorResponse._format_from_drf_validation_error_detail(
                DrfValidationErrorResponseDetail.convert_error_detail_to_dict(detail)
            ),
            api_error_code=ApiErrorCodeNumeric.VALIDATION_INVALID_INPUT,
        )

    @classmethod
    def handle_exception(cls, exc: Exception) -> JsonResponse:
        """Routes different types of exceptions to their appropriate handlers."""
        if isinstance(exc, DjangoValidationError):
            return ErrorResponse._from_django_validation_error(exc)
        if isinstance(exc, DrfValidationError):
            converted = AppValidationException._detect_and_convert_from_drf_exception(exc)
            if converted:
                exc = converted
            return ErrorResponse._from_validation_error(exc)
        for exception_types, handler_fn in cls._handler_registry:
            if isinstance(exc, exception_types):
                return handler_fn(exc)
        # Not registered: consumers register their own APIException subclass handlers after import, and a
        # registered catch-all would shadow them (first-match registry).
        if isinstance(exc, APIException):
            return ErrorResponse._from_api_exception(exc)
        return ErrorResponse._from_unhandled_exception(exc)


ErrorResponse.register_handler(DrfValidationError, ErrorResponse._from_validation_error)
# Routed by handle_exception; registered so custom_exception_handler answers in JSON under DEBUG.
ErrorResponse.register_handler(DjangoValidationError, ErrorResponse._from_django_validation_error)
ErrorResponse.register_handler(IntegrityError, ErrorResponse._from_unhandled_integrity_error)
ErrorResponse.register_handler((NotAuthenticated, AuthenticationFailed), ErrorResponse._from_authentication_exception)
ErrorResponse.register_handler(ParseError, ErrorResponse._from_content_type_exception)
ErrorResponse.register_handler(UnsupportedMediaType, ErrorResponse._from_unsupported_media_type_exception)
ErrorResponse.register_handler(MethodNotAllowed, ErrorResponse._from_method_not_allowed_exception)
ErrorResponse.register_handler((Http404, NotFound), ErrorResponse._from_http_404_exception)
ErrorResponse.register_handler(
    (PermissionDenied, DjangoPermissionDenied), ErrorResponse._from_permission_denied_exception
)
ErrorResponse.register_handler(DisallowedHost, ErrorResponse._from_disallowed_host_exception)
ErrorResponse.register_handler(SuspiciousOperation, ErrorResponse._from_suspicious_operation)
