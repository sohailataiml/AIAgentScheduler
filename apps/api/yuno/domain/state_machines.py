"""Run and node state machines.

Transitions are enforced centrally so no service can invent one. The database
additionally guards every transition with a conditional UPDATE on the current
status and lease token, which is what stops a stale worker from committing.

```text
run:  pending -> running -> succeeded|failed|cancelled|timed_out
node: pending -> queued -> running -> succeeded
                             |-> retry_wait -> queued
                             |-> failed|cancelled|timed_out
```
"""

from __future__ import annotations

from yuno.core.errors import IllegalStateTransitionError
from yuno.domain.enums import RunNodeStatus, RunStatus

RUN_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.PENDING: frozenset(
        {RunStatus.RUNNING, RunStatus.CANCELLED, RunStatus.FAILED, RunStatus.TIMED_OUT}
    ),
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.TIMED_OUT,
        }
    ),
    RunStatus.SUCCEEDED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
    RunStatus.TIMED_OUT: frozenset(),
}

NODE_TRANSITIONS: dict[RunNodeStatus, frozenset[RunNodeStatus]] = {
    RunNodeStatus.PENDING: frozenset({RunNodeStatus.QUEUED, RunNodeStatus.CANCELLED}),
    RunNodeStatus.QUEUED: frozenset(
        {
            RunNodeStatus.RUNNING,
            RunNodeStatus.CANCELLED,
            RunNodeStatus.FAILED,
            RunNodeStatus.TIMED_OUT,
        }
    ),
    RunNodeStatus.RUNNING: frozenset(
        {
            RunNodeStatus.SUCCEEDED,
            RunNodeStatus.RETRY_WAIT,
            RunNodeStatus.FAILED,
            RunNodeStatus.CANCELLED,
            RunNodeStatus.TIMED_OUT,
            # A lease sweeper returns an abandoned node to the queue.
            RunNodeStatus.QUEUED,
        }
    ),
    RunNodeStatus.RETRY_WAIT: frozenset(
        {RunNodeStatus.QUEUED, RunNodeStatus.CANCELLED, RunNodeStatus.FAILED}
    ),
    RunNodeStatus.SUCCEEDED: frozenset(),
    RunNodeStatus.FAILED: frozenset(),
    RunNodeStatus.CANCELLED: frozenset(),
    RunNodeStatus.TIMED_OUT: frozenset(),
}


def can_transition_run(current: RunStatus, requested: RunStatus) -> bool:
    return requested in RUN_TRANSITIONS[current]


def can_transition_node(current: RunNodeStatus, requested: RunNodeStatus) -> bool:
    return requested in NODE_TRANSITIONS[current]


def assert_run_transition(current: RunStatus, requested: RunStatus) -> None:
    if not can_transition_run(current, requested):
        raise IllegalStateTransitionError("run", current.value, requested.value)


def assert_node_transition(current: RunNodeStatus, requested: RunNodeStatus) -> None:
    if not can_transition_node(current, requested):
        raise IllegalStateTransitionError("run_node", current.value, requested.value)


def derive_run_status(node_statuses: list[RunNodeStatus], *, cancel_requested: bool) -> RunStatus:
    """Run status is derived from its nodes, never set independently.

    Precedence matters: a run that has any terminal failure is failed even if
    other branches are still finishing, because the failing node already ended
    the run's happy path.
    """
    if not node_statuses:
        return RunStatus.PENDING

    statuses = set(node_statuses)

    if RunNodeStatus.TIMED_OUT in statuses:
        return RunStatus.TIMED_OUT
    if RunNodeStatus.FAILED in statuses:
        return RunStatus.FAILED
    if cancel_requested and not statuses <= _NODE_TERMINAL:
        return RunStatus.CANCELLED
    if RunNodeStatus.CANCELLED in statuses and statuses <= _NODE_TERMINAL:
        return RunStatus.CANCELLED
    if statuses == {RunNodeStatus.SUCCEEDED}:
        return RunStatus.SUCCEEDED
    if statuses <= {RunNodeStatus.PENDING}:
        return RunStatus.PENDING
    return RunStatus.RUNNING


_NODE_TERMINAL = frozenset(
    {
        RunNodeStatus.SUCCEEDED,
        RunNodeStatus.FAILED,
        RunNodeStatus.CANCELLED,
        RunNodeStatus.TIMED_OUT,
    }
)


__all__ = [
    "NODE_TRANSITIONS",
    "RUN_TRANSITIONS",
    "assert_node_transition",
    "assert_run_transition",
    "can_transition_node",
    "can_transition_run",
    "derive_run_status",
]
