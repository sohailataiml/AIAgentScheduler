"""Structured logging.

Emits JSON lines with a stable field set: `timestamp`, `level`, `service`,
`correlation_id`, `run_id`, `node_id`, `agent_id`, `event`. Correlation context is
carried in context variables so worker jobs and request handlers share the same
shape without threading arguments everywhere.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from typing import Any

import structlog
from structlog.contextvars import bind_contextvars, clear_contextvars, unbind_contextvars

from yuno.core.config import Settings

_CONTEXT_KEYS = ("correlation_id", "run_id", "run_node_id", "agent_id", "workspace_id")

_SENSITIVE_SUBSTRINGS = ("token", "secret", "password", "authorization", "api_key", "apikey")
_REDACTED = "***redacted***"


def _redact_sensitive(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Best-effort scrub of secret-looking keys before anything is written."""
    for key in list(event_dict):
        lowered = key.lower()
        if any(marker in lowered for marker in _SENSITIVE_SUBSTRINGS) and event_dict[key]:
            event_dict[key] = _REDACTED
    return event_dict


def configure_logging(settings: Settings, *, service_name: str | None = None) -> None:
    """Install the structlog + stdlib logging pipeline. Safe to call repeatedly."""
    level = getattr(logging, settings.log_level, logging.INFO)

    processors: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True, key="timestamp"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        _redact_sensitive,
    ]
    if settings.log_format == "json":
        processors.append(structlog.processors.JSONRenderer())
    else:
        processors.append(structlog.dev.ConsoleRenderer(colors=False))

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=level,
        force=True,
    )
    for noisy in ("uvicorn.access", "uvicorn.error", "sqlalchemy.engine", "alembic"):
        logging.getLogger(noisy).setLevel(max(level, logging.WARNING))

    clear_contextvars()
    bind_contextvars(service=service_name or settings.service_name)


def get_logger(name: str | None = None) -> Any:
    """Return a lazily-bound logger; `name` becomes the `logger_name` field.

    Passing the name as an initial value (rather than calling `.bind()`) keeps
    the proxy lazy. That matters because modules create their logger at import
    time, before `configure_logging` runs - eagerly binding here would freeze
    structlog's default console renderer in place and silently ignore
    `LOG_FORMAT`.

    The field is `logger_name` rather than `logger` because `logger` is a
    reserved keyword of `structlog.wrap_logger`.
    """
    return structlog.get_logger(logger_name=name) if name else structlog.get_logger()


@contextmanager
def log_context(**bindings: Any) -> Iterator[None]:
    """Bind correlation fields for the duration of a block."""
    filtered = {key: value for key, value in bindings.items() if value is not None}
    tokens = bind_contextvars(**filtered)
    try:
        yield
    finally:
        unbind_contextvars(*filtered)
        del tokens


__all__ = ["_CONTEXT_KEYS", "configure_logging", "get_logger", "log_context"]
