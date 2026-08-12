"""HTTP middleware: correlation context, structured access logs, and metrics.

These are pure ASGI middleware rather than `BaseHTTPMiddleware` subclasses, for
two reasons that both matter here:

* `BaseHTTPMiddleware` runs the downstream app in a separate anyio task, which
  breaks SQLAlchemy's async greenlet context when a dependency's teardown runs
  after an exception (`MissingGreenlet` on session rollback).
* It also buffers responses in ways that fight with server-sent events, and SSE
  is the platform's realtime transport.
"""

from __future__ import annotations

import time
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from yuno.api.errors import CORRELATION_HEADER
from yuno.core.ids import new_correlation_id
from yuno.core.logging import get_logger, log_context
from yuno.observability.metrics import HTTP_REQUEST_DURATION, HTTP_REQUESTS

logger = get_logger("yuno.http")

TRACEPARENT_HEADER = "traceparent"
CORRELATION_HEADER_LOWER = CORRELATION_HEADER.lower()


class CorrelationMiddleware:
    """Assign or propagate a correlation id and bind it to the log context."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        correlation_id = headers.get(CORRELATION_HEADER_LOWER) or new_correlation_id()

        # `request.state` is backed by scope["state"], so handlers and exception
        # handlers both see these values.
        state: dict[str, Any] = scope.setdefault("state", {})
        state["correlation_id"] = correlation_id
        # W3C trace context is propagated verbatim so downstream jobs and the
        # runtime adapter can join the same trace.
        state["traceparent"] = headers.get(TRACEPARENT_HEADER)

        async def send_with_header(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[CORRELATION_HEADER] = correlation_id
            await send(message)

        with log_context(correlation_id=correlation_id):
            await self.app(scope, receive, send_with_header)


class AccessLogMiddleware:
    """One structured log line and one metric observation per request."""

    def __init__(self, app: ASGIApp, *, excluded_paths: frozenset[str] = frozenset()) -> None:
        self.app = app
        self._excluded_paths = excluded_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status_code = 500

        async def send_with_metrics(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_with_metrics)
        except Exception:
            self._record(scope, started, 500)
            logger.exception("http.request_failed", method=scope.get("method"))
            raise

        self._record(scope, started, status_code)

    def _record(self, scope: Scope, started: float, status_code: int) -> None:
        duration = time.perf_counter() - started
        method = str(scope.get("method", "GET"))
        route = _route_template(scope)

        HTTP_REQUESTS.labels(method, route, str(status_code)).inc()
        HTTP_REQUEST_DURATION.labels(method, route).observe(duration)

        if scope.get("path") not in self._excluded_paths:
            logger.info(
                "http.request",
                method=method,
                route=route,
                status=status_code,
                duration_ms=round(duration * 1000, 2),
            )


def _route_template(scope: Scope) -> str:
    """Use the route pattern, not the raw path, to keep metric cardinality low."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    return str(path) if path else "unmatched"


__all__ = ["TRACEPARENT_HEADER", "AccessLogMiddleware", "CorrelationMiddleware"]
