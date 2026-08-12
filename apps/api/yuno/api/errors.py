"""Problem-details error contract.

Every failure leaving the API has the same shape:

```json
{"code": "...", "message": "...", "details": {...}, "correlationId": "..."}
```
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from yuno.core.errors import YunoError
from yuno.core.logging import get_logger

logger = get_logger(__name__)

CORRELATION_HEADER = "X-Correlation-Id"

# Spelled out rather than imported: Starlette renamed its 422 constant and
# emits a DeprecationWarning for the old spelling.
HTTP_422_UNPROCESSABLE = 422


class ErrorBody(BaseModel):
    """Machine-readable error payload returned by every failing endpoint."""

    code: str = Field(description="Stable machine-readable error code.")
    message: str = Field(description="Human-readable summary; safe to display.")
    details: dict[str, Any] = Field(default_factory=dict)
    correlation_id: str = Field(alias="correlationId", default="")

    model_config = {"populate_by_name": True}


def _correlation_id(request: Request) -> str:
    value = getattr(request.state, "correlation_id", None)
    return str(value) if value else ""


def error_response(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    body = ErrorBody(
        code=code,
        message=message,
        details=details or {},
        correlationId=_correlation_id(request),
    )
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(by_alias=True),
        headers={CORRELATION_HEADER: body.correlation_id} if body.correlation_id else None,
    )


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(YunoError)
    async def _handle_domain_error(request: Request, exc: YunoError) -> JSONResponse:
        if exc.http_status >= 500:
            logger.error("api.domain_error", code=exc.code, error=exc.message)
        else:
            logger.info("api.domain_error", code=exc.code, error=exc.message)
        return error_response(
            request,
            status_code=exc.http_status,
            code=exc.code,
            message=exc.message,
            details=exc.details,
        )

    @app.exception_handler(PydanticValidationError)
    async def _handle_policy_validation(
        request: Request, exc: PydanticValidationError
    ) -> JSONResponse:
        """Policy objects are validated inside services too.

        Constructing a `ScheduleConfig` or an agent policy snapshot raises a
        plain pydantic error; surfacing it as 422 keeps one error contract
        instead of leaking a 500 for a bad cron expression.
        """
        return error_response(
            request,
            status_code=HTTP_422_UNPROCESSABLE,
            code="validation_failed",
            message="The supplied configuration failed validation.",
            details={"errors": _safe_pydantic_errors(exc)},
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_request_validation(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return error_response(
            request,
            status_code=HTTP_422_UNPROCESSABLE,
            code="validation_failed",
            message="The request body or parameters failed validation.",
            details={"errors": _safe_validation_errors(exc)},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return error_response(
            request,
            status_code=exc.status_code,
            code=_code_for_status(exc.status_code),
            message=str(exc.detail),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("api.unhandled_error", error=type(exc).__name__)
        return error_response(
            request,
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code="internal_error",
            message="An unexpected error occurred.",
        )


def _safe_validation_errors(exc: RequestValidationError) -> list[dict[str, Any]]:
    """Strip the offending input out of validation errors so nothing leaks."""
    return [_safe_error(error) for error in exc.errors()]


def _safe_pydantic_errors(exc: PydanticValidationError) -> list[dict[str, Any]]:
    return [_safe_error(error) for error in exc.errors()]


def _safe_error(error: Any) -> dict[str, Any]:
    """Keep the location, type, and message; never echo the submitted value."""
    return {
        "loc": [str(part) for part in error.get("loc", ())],
        "type": error.get("type", "value_error"),
        "msg": error.get("msg", "invalid value"),
    }


_STATUS_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    422: "validation_failed",
    429: "rate_limited",
    503: "dependency_unavailable",
}


def _code_for_status(status_code: int) -> str:
    return _STATUS_CODES.get(status_code, "http_error")


__all__ = ["CORRELATION_HEADER", "ErrorBody", "error_response", "register_exception_handlers"]
