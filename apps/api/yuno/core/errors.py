"""Domain error hierarchy.

Every error carries a stable machine-readable `code` that the API surfaces in a
problem-details payload. Messages are safe to show to an operator; they never
embed secrets or raw runtime payloads.
"""

from __future__ import annotations

from typing import Any


class YunoError(Exception):
    """Base class for all deliberate Yuno failures."""

    code: str = "internal_error"
    http_status: int = 500

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details or {}


class NotFoundError(YunoError):
    code = "not_found"
    http_status = 404


class ConflictError(YunoError):
    code = "conflict"
    http_status = 409


class ValidationFailedError(YunoError):
    code = "validation_failed"
    http_status = 422


class IdempotencyConflictError(ConflictError):
    code = "idempotency_key_reused"


class IllegalStateTransitionError(ConflictError):
    code = "illegal_state_transition"

    def __init__(self, entity: str, current: str, requested: str) -> None:
        super().__init__(
            f"{entity} cannot transition from '{current}' to '{requested}'",
            details={"entity": entity, "current": current, "requested": requested},
        )


class DependencyUnavailableError(YunoError):
    code = "dependency_unavailable"
    http_status = 503


# --- Runtime port errors --------------------------------------------------
# These four classes form the complete error contract of `AgentRuntime`.
# Adapters translate every runtime-specific failure into one of them so that no
# OpenClaw-specific type reaches the domain.


class AgentRuntimeError(YunoError):
    """Base class for agent runtime failures."""

    code = "runtime_error"
    http_status = 502
    retryable: bool = False


class RuntimeUnavailable(AgentRuntimeError):
    code = "runtime_unavailable"
    retryable = True


class RuntimeTimeout(AgentRuntimeError):
    code = "runtime_timeout"
    retryable = True


class RuntimeRejected(AgentRuntimeError):
    """The runtime understood the request and refused it. Not retryable."""

    code = "runtime_rejected"
    retryable = False


class RuntimeProtocolError(AgentRuntimeError):
    """The runtime produced output Yuno could not parse."""

    code = "runtime_protocol_error"
    retryable = False


__all__ = [
    "AgentRuntimeError",
    "ConflictError",
    "DependencyUnavailableError",
    "IdempotencyConflictError",
    "IllegalStateTransitionError",
    "NotFoundError",
    "RuntimeProtocolError",
    "RuntimeRejected",
    "RuntimeTimeout",
    "RuntimeUnavailable",
    "ValidationFailedError",
    "YunoError",
]
