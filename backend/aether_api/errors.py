"""Centralized error handling: every failure becomes the same JSON shape,

    {"error": {"code": "...", "message": "...", "request_id": "..."}}

Clients get a stable code and a safe message. Internal details (file paths,
engine stderr, tracebacks) go to the server log only, keyed by request id.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException as StarletteHTTPException

from aether_bench import (
    BenchmarkError,
    BenchmarkOutputError,
    BenchmarkProcessError,
    BenchmarkTimeoutError,
    ExecutableNotFoundError,
)

from .models import ErrorBody, ErrorResponse
from .rate_limit import RateLimitedError
from .telemetry import TelemetryBusyError, TelemetryStoppedError, TelemetryUnavailableError
from .telemetry_store import DeviceIdUnavailableError, TelemetryRateLimitError
from .telemetry_stream import TelemetryStreamClosedError, TelemetryStreamLimitError

logger = logging.getLogger("aether.api.errors")

# Seconds a client should wait before retrying a busy benchmark endpoint.
_BUSY_RETRY_AFTER_S = 5


class BenchmarkBusyError(Exception):
    """Another benchmark is already running."""


class AccessDeniedError(Exception):
    """The caller may not use this endpoint (e.g. not on localhost)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

class ServiceError(Exception):
    """A refusal with a stable, client-safe code. Subclasses set the defaults."""

    status = 400
    code = "bad_request"
    message = "The request was refused."

    def __init__(self, message: Optional[str] = None, *, code: Optional[str] = None,
                 status: Optional[int] = None, headers: Optional[dict[str, str]] = None) -> None:
        super().__init__(message or self.message)
        self.message = message or self.message
        self.code = code or self.code
        self.status = status or self.status
        self.headers = headers


class AuthenticationRequiredError(ServiceError):
    status, code, message = 401, "authentication_required", "Sign in to use this endpoint."


class NotFoundError(ServiceError):
    status, code, message = 404, "not_found", "Not found."


class ConflictError(ServiceError):
    status, code, message = 409, "conflict", "The request conflicts with the current state."


# Engine failure -> (HTTP status, code, client-safe message). The engine is an
# upstream dependency: unavailable is 503, slow is 504, wrong answer is 502.
_ENGINE_ERRORS: list[tuple[type[BenchmarkError], int, str, str]] = [
    (ExecutableNotFoundError, 503, "engine_not_built", "The C++ engine is not built on this server."),
    (BenchmarkTimeoutError, 504, "engine_timeout", "The C++ engine did not respond in time."),
    (BenchmarkProcessError, 502, "engine_failed", "The C++ engine exited with an error."),
    (BenchmarkOutputError, 502, "engine_bad_output", "The C++ engine returned invalid data."),
]


# Database failures the client can retry (server down, pool exhausted,
# statement timeout) versus anything else (e.g. a constraint violation).
_DATABASE_UNAVAILABLE = (OperationalError, InterfaceError, PoolTimeoutError)


def engine_error_info(exc: BenchmarkError) -> tuple[int, str, str]:
    """(HTTP status, error code, client-safe message) for an engine failure."""
    for error_type, status, code, message in _ENGINE_ERRORS:
        if isinstance(exc, error_type):
            return status, code, message
    return 502, "engine_error", "The C++ engine failed."


def _request_id(request: Request) -> Optional[str]:
    return getattr(request.state, "request_id", None)


def error_response(request: Request, status: int, code: str, message: str,
                   details: Optional[list[dict[str, Any]]] = None,
                   headers: Optional[dict[str, str]] = None) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message,
                                         request_id=_request_id(request), details=details))
    all_headers = dict(headers or {})
    if rid := _request_id(request):
        all_headers["X-Request-ID"] = rid
    return JSONResponse(status_code=status, content=body.model_dump(exclude_none=True),
                        headers=all_headers or None)


async def _access_denied(request: Request, exc: AccessDeniedError) -> JSONResponse:
    logger.warning("access denied", extra={"fields": {
        "request_id": _request_id(request), "code": exc.code, "path": request.url.path,
        "client": request.client.host if request.client else None}})
    return error_response(request, 403, exc.code, exc.message)


async def _service_error(request: Request, exc: ServiceError) -> JSONResponse:
    if exc.status in (401, 403):
        logger.warning("request refused", extra={"fields": {
            "request_id": _request_id(request), "code": exc.code, "path": request.url.path}})
    return error_response(request, exc.status, exc.code, exc.message, headers=exc.headers)


async def _rate_limited(request: Request, exc: RateLimitedError) -> JSONResponse:
    return error_response(request, 429, "rate_limited", "Too many failed attempts; try again later.",
                          headers={"Retry-After": str(exc.retry_after_s)})


async def _benchmark_busy(request: Request, exc: BenchmarkBusyError) -> JSONResponse:
    return error_response(request, 429, "benchmark_busy",
                          "Another benchmark is running; retry after it finishes.",
                          headers={"Retry-After": str(_BUSY_RETRY_AFTER_S)})


async def _engine_error(request: Request, exc: BenchmarkError) -> JSONResponse:
    status, code, message = engine_error_info(exc)
    logger.error("engine call failed", extra={"fields": {
        "request_id": _request_id(request), "error_type": type(exc).__name__,
        "detail": str(exc), "stderr": getattr(exc, "stderr", None)}})
    return error_response(request, status, code, message)


async def _database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    driver_error = getattr(exc, "orig", None)
    # SQLSTATE and constraint name identify the problem without logging SQL
    # parameters; the reason line is redacted by the connection layer.
    logger.error("database operation failed", extra={"fields": {
        "request_id": _request_id(request), "path": request.url.path,
        "error_type": type(driver_error or exc).__name__,
        "sqlstate": getattr(driver_error, "sqlstate", None),
        "constraint": getattr(getattr(driver_error, "diag", None), "constraint_name", None),
        "reason": request.app.state.database.safe_reason(exc)}})
    if isinstance(exc, _DATABASE_UNAVAILABLE):
        return error_response(request, 503, "database_unavailable",
                              "The database is unavailable; try again later.")
    return error_response(request, 500, "database_error", "A database error occurred.")


async def _telemetry_unavailable(request: Request, exc: Exception) -> JSONResponse:
    # Already logged with its traceback where it was raised.
    return error_response(request, 503, "telemetry_unavailable",
                          "Hardware telemetry could not be collected.")


async def _telemetry_busy(request: Request, exc: Exception) -> JSONResponse:
    return error_response(request, 429, "telemetry_busy",
                          "Another telemetry recording is running; retry after it finishes.",
                          headers={"Retry-After": str(_BUSY_RETRY_AFTER_S)})


async def _telemetry_rate_limited(request: Request, exc: Exception) -> JSONResponse:
    return error_response(request, 429, "telemetry_rate_limited",
                          "Too many telemetry readings saved in the last hour; nothing was saved.",
                          headers={"Retry-After": "60"})


async def _telemetry_stream_limit(request: Request, exc: Exception) -> JSONResponse:
    return error_response(request, 429, "telemetry_stream_limit",
                          "Too many telemetry streams are open; close one and retry.",
                          headers={"Retry-After": str(_BUSY_RETRY_AFTER_S)})


async def _telemetry_stream_closed(request: Request, exc: Exception) -> JSONResponse:
    return error_response(request, 503, "telemetry_stream_closed",
                          "Telemetry streaming is shutting down.")


async def _telemetry_stopped(request: Request, exc: Exception) -> JSONResponse:
    return error_response(request, 503, "telemetry_stopped",
                          "Telemetry monitoring is stopped; POST /api/v1/telemetry/resume to restart it.")


async def _device_id_unavailable(request: Request, exc: Exception) -> JSONResponse:
    logger.error("telemetry not saved: device id unavailable", extra={"fields": {
        "request_id": _request_id(request)}})
    return error_response(request, 503, "device_id_unavailable",
                          "This machine has no device id, so readings cannot be saved.")


async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    codes = {404: "not_found", 405: "method_not_allowed"}
    message = exc.detail if isinstance(exc.detail, str) else "HTTP error"
    return error_response(request, exc.status_code, codes.get(exc.status_code, "http_error"), message)


async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Report where and why, but never echo the submitted input back.
    details = [{"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")}
               for e in exc.errors()]
    return error_response(request, 422, "validation_error", "Request validation failed.", details)


async def _unhandled_error(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error", extra={"fields": {
        "request_id": _request_id(request), "path": request.url.path}})
    return error_response(request, 500, "internal_error", "An internal error occurred.")


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AccessDeniedError, _access_denied)  # type: ignore[arg-type]
    app.add_exception_handler(ServiceError, _service_error)  # type: ignore[arg-type]
    app.add_exception_handler(RateLimitedError, _rate_limited)  # type: ignore[arg-type]
    app.add_exception_handler(BenchmarkBusyError, _benchmark_busy)  # type: ignore[arg-type]
    app.add_exception_handler(BenchmarkError, _engine_error)  # type: ignore[arg-type]
    app.add_exception_handler(SQLAlchemyError, _database_error)  # type: ignore[arg-type]
    app.add_exception_handler(TelemetryUnavailableError, _telemetry_unavailable)
    app.add_exception_handler(TelemetryBusyError, _telemetry_busy)
    app.add_exception_handler(TelemetryStoppedError, _telemetry_stopped)
    app.add_exception_handler(DeviceIdUnavailableError, _device_id_unavailable)
    app.add_exception_handler(TelemetryRateLimitError, _telemetry_rate_limited)
    app.add_exception_handler(TelemetryStreamLimitError, _telemetry_stream_limit)
    app.add_exception_handler(TelemetryStreamClosedError, _telemetry_stream_closed)
    app.add_exception_handler(StarletteHTTPException, _http_error)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _validation_error)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, _unhandled_error)
