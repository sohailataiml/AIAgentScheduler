from __future__ import annotations

import pytest

from yuno.core.errors import (
    AgentRuntimeError,
    ConflictError,
    IllegalStateTransitionError,
    NotFoundError,
    RuntimeProtocolError,
    RuntimeRejected,
    RuntimeTimeout,
    RuntimeUnavailable,
    ValidationFailedError,
    YunoError,
)


@pytest.mark.parametrize(
    ("error", "code", "status"),
    [
        (NotFoundError("gone"), "not_found", 404),
        (ConflictError("clash"), "conflict", 409),
        (ValidationFailedError("bad"), "validation_failed", 422),
    ],
)
def test_domain_errors_carry_stable_codes(error: YunoError, code: str, status: int) -> None:
    assert error.code == code
    assert error.http_status == status


def test_illegal_transition_records_both_states() -> None:
    error = IllegalStateTransitionError("run_node", "succeeded", "running")

    assert error.details == {
        "entity": "run_node",
        "current": "succeeded",
        "requested": "running",
    }
    assert error.http_status == 409


@pytest.mark.parametrize(
    ("error", "retryable"),
    [
        (RuntimeUnavailable("down"), True),
        (RuntimeTimeout("slow"), True),
        (RuntimeRejected("refused"), False),
        (RuntimeProtocolError("garbled"), False),
    ],
)
def test_runtime_errors_declare_retryability(error: AgentRuntimeError, retryable: bool) -> None:
    assert error.retryable is retryable
