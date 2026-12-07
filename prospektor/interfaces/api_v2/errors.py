"""The one error envelope: `ApiError`, and the handlers that turn every failure into it."""

import logging
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from prospektor.interfaces.api_v2.schemas.errors import ErrorEnvelope

logger = logging.getLogger(__name__)

_STATUS_CODES = {
    400: "bad_request",
    401: "unauthenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    410: "gone",
    413: "payload_too_large",
    422: "validation_failed",
    429: "rate_limited",
    503: "unavailable",
}
_STATUS_MESSAGES = {
    404: "Not found.",
    405: "This method is not allowed on this path.",
}
_INTERNAL_MESSAGE = "Something went wrong on our side. Quote the request id if you contact support."


class ApiError(Exception):
    """Raise from a router, a dependency or a service adapter; middleware sends it with `send_error`."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        fields: Mapping[str, str] | None = None,
        details: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.fields = dict(fields) if fields else None
        self.details = dict(details) if details else None
        self.headers = dict(headers) if headers else {}

    def body(self, request_id: str) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.fields:
            error["fields"] = self.fields
        if self.details:
            error["details"] = self.details
        error["request_id"] = request_id
        return {"error": error}

    def response(self, request_id: str) -> JSONResponse:
        return JSONResponse(self.body(request_id), status_code=self.status, headers=self.headers)


def not_found(message: str = "Not found.") -> ApiError:
    """Also the answer for another organisation's record: exactly as if it did not exist."""
    return ApiError(404, "not_found", message)


def unauthenticated(message: str = "Sign in or send a valid API key.", *, key_sent: bool = False) -> ApiError:
    return ApiError(401, "unauthenticated", message, headers={"WWW-Authenticate": "Bearer"} if key_sent else None)


def internal() -> ApiError:
    return ApiError(500, "internal", _INTERNAL_MESSAGE)


def unavailable(message: str = "The service is temporarily unavailable. Try again shortly.") -> ApiError:
    return ApiError(503, "unavailable", message, headers={"Retry-After": "1"})


def is_outage(error: BaseException) -> bool:
    """Postgres unreachable, out of connections, or a statement past its timeout: not a fault in the code."""
    if isinstance(error, OperationalError | InterfaceError | PoolTimeout):
        return True
    return isinstance(error, DBAPIError) and error.connection_invalidated


def from_unhandled(error: BaseException) -> ApiError:
    """What an exception nobody handled is answered with."""
    return unavailable() if is_outage(error) else internal()


def validation_failed(fields: Mapping[str, str], message: str = "The request is not valid.") -> ApiError:
    return ApiError(422, "validation_failed", message, fields=fields)


# Every route may answer with the envelope: what the OpenAPI document shows for the errors common to all.
COMMON_RESPONSES: dict[int | str, dict[str, Any]] = {
    "default": {"model": ErrorEnvelope, "description": "Any error, in the error envelope."}
}


def error_responses(*errors: str) -> dict[int | str, dict[str, Any]]:
    """A route's own errors for OpenAPI, as the reference's Errors column writes them: `"409 email_taken"`."""
    codes: dict[int, list[str]] = {}
    for error in errors:
        status, _, code = error.partition(" ")
        codes.setdefault(int(status), []).append(code)
    return {
        status: {
            "model": ErrorEnvelope,
            "description": ", ".join(f"`{code}`" for code in named),
            "x-error-codes": named,
        }
        for status, named in codes.items()
    }


def request_id_of(scope: Mapping[str, Any]) -> str:
    return scope.get("state", {}).get("request_id", "")


def _field_path(location: tuple[Any, ...]) -> str:
    """`("body", "sources", 0, "name")` -> `sources.0.name`; header and query names stay as sent."""
    parts = location[1:] if location and location[0] in ("body", "query", "path", "header", "cookie") else location
    return ".".join(str(part) for part in parts) or str(location[0]) if location else "body"


def from_validation(error: RequestValidationError) -> ApiError:
    problems = error.errors()
    if any(problem["type"] == "json_invalid" for problem in problems):
        return ApiError(400, "bad_request", "The request body is not valid JSON.")
    fields = {_field_path(tuple(problem["loc"])): problem["msg"] for problem in problems}
    return validation_failed(fields)


def from_http(error: HTTPException) -> ApiError:
    code = _STATUS_CODES.get(error.status_code, "internal" if error.status_code >= 500 else "bad_request")
    message = _STATUS_MESSAGES.get(error.status_code) or str(error.detail)
    return ApiError(error.status_code, code, message, headers=error.headers)


def install_error_handlers(app: FastAPI) -> None:
    """Failures below the middleware. An unhandled exception is caught by the request-id middleware."""

    async def api_error(request: Request, error: ApiError) -> JSONResponse:
        return error.response(request_id_of(request.scope))

    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        return from_http(error).response(request_id_of(request.scope))

    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        return from_validation(error).response(request_id_of(request.scope))

    app.add_exception_handler(ApiError, api_error)  # type: ignore[arg-type]
    app.add_exception_handler(HTTPException, http_error)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, validation_error)  # type: ignore[arg-type]
