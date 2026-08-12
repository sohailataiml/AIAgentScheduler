from __future__ import annotations

import pytest

from yuno.core.errors import IllegalStateTransitionError
from yuno.domain.enums import RunNodeStatus, RunStatus
from yuno.domain.state_machines import (
    assert_node_transition,
    assert_run_transition,
    derive_run_status,
)


class TestRunTransitions:
    @pytest.mark.parametrize(
        ("current", "requested"),
        [
            (RunStatus.PENDING, RunStatus.RUNNING),
            (RunStatus.RUNNING, RunStatus.SUCCEEDED),
            (RunStatus.RUNNING, RunStatus.FAILED),
            (RunStatus.RUNNING, RunStatus.CANCELLED),
            (RunStatus.RUNNING, RunStatus.TIMED_OUT),
        ],
    )
    def test_allows_legal_moves(self, current: RunStatus, requested: RunStatus) -> None:
        assert_run_transition(current, requested)

    @pytest.mark.parametrize(
        ("current", "requested"),
        [
            (RunStatus.SUCCEEDED, RunStatus.RUNNING),
            (RunStatus.FAILED, RunStatus.SUCCEEDED),
            (RunStatus.CANCELLED, RunStatus.RUNNING),
            (RunStatus.PENDING, RunStatus.SUCCEEDED),
        ],
    )
    def test_rejects_illegal_moves(self, current: RunStatus, requested: RunStatus) -> None:
        with pytest.raises(IllegalStateTransitionError) as error:
            assert_run_transition(current, requested)

        assert error.value.details["current"] == current.value
        assert error.value.details["requested"] == requested.value

    @pytest.mark.parametrize("status", list(RunStatus))
    def test_terminal_statuses_accept_nothing(self, status: RunStatus) -> None:
        if not status.is_terminal:
            pytest.skip("not a terminal status")
        for target in RunStatus:
            with pytest.raises(IllegalStateTransitionError):
                assert_run_transition(status, target)


class TestNodeTransitions:
    @pytest.mark.parametrize(
        ("current", "requested"),
        [
            (RunNodeStatus.PENDING, RunNodeStatus.QUEUED),
            (RunNodeStatus.QUEUED, RunNodeStatus.RUNNING),
            (RunNodeStatus.RUNNING, RunNodeStatus.SUCCEEDED),
            (RunNodeStatus.RUNNING, RunNodeStatus.RETRY_WAIT),
            (RunNodeStatus.RETRY_WAIT, RunNodeStatus.QUEUED),
            # A lease sweeper returns an abandoned node to the queue.
            (RunNodeStatus.RUNNING, RunNodeStatus.QUEUED),
        ],
    )
    def test_allows_legal_moves(self, current: RunNodeStatus, requested: RunNodeStatus) -> None:
        assert_node_transition(current, requested)

    @pytest.mark.parametrize(
        ("current", "requested"),
        [
            (RunNodeStatus.SUCCEEDED, RunNodeStatus.RUNNING),
            (RunNodeStatus.FAILED, RunNodeStatus.SUCCEEDED),
            (RunNodeStatus.PENDING, RunNodeStatus.RUNNING),
            (RunNodeStatus.QUEUED, RunNodeStatus.SUCCEEDED),
            (RunNodeStatus.CANCELLED, RunNodeStatus.QUEUED),
        ],
    )
    def test_rejects_illegal_moves(self, current: RunNodeStatus, requested: RunNodeStatus) -> None:
        with pytest.raises(IllegalStateTransitionError):
            assert_node_transition(current, requested)


class TestDeriveRunStatus:
    def test_no_nodes_is_pending(self) -> None:
        assert derive_run_status([], cancel_requested=False) is RunStatus.PENDING

    def test_all_pending_is_pending(self) -> None:
        statuses = [RunNodeStatus.PENDING, RunNodeStatus.PENDING]

        assert derive_run_status(statuses, cancel_requested=False) is RunStatus.PENDING

    def test_all_succeeded_is_succeeded(self) -> None:
        statuses = [RunNodeStatus.SUCCEEDED, RunNodeStatus.SUCCEEDED]

        assert derive_run_status(statuses, cancel_requested=False) is RunStatus.SUCCEEDED

    def test_any_running_node_keeps_the_run_running(self) -> None:
        statuses = [RunNodeStatus.SUCCEEDED, RunNodeStatus.RUNNING]

        assert derive_run_status(statuses, cancel_requested=False) is RunStatus.RUNNING

    def test_a_retry_wait_keeps_the_run_running(self) -> None:
        statuses = [RunNodeStatus.RETRY_WAIT]

        assert derive_run_status(statuses, cancel_requested=False) is RunStatus.RUNNING

    def test_a_failed_node_fails_the_run(self) -> None:
        statuses = [RunNodeStatus.SUCCEEDED, RunNodeStatus.FAILED]

        assert derive_run_status(statuses, cancel_requested=False) is RunStatus.FAILED

    def test_a_timed_out_node_outranks_a_failure(self) -> None:
        statuses = [RunNodeStatus.FAILED, RunNodeStatus.TIMED_OUT]

        assert derive_run_status(statuses, cancel_requested=False) is RunStatus.TIMED_OUT

    def test_cancellation_with_work_still_in_flight_is_cancelled(self) -> None:
        statuses = [RunNodeStatus.RUNNING, RunNodeStatus.SUCCEEDED]

        assert derive_run_status(statuses, cancel_requested=True) is RunStatus.CANCELLED

    def test_cancelled_nodes_that_all_finished_are_cancelled(self) -> None:
        statuses = [RunNodeStatus.SUCCEEDED, RunNodeStatus.CANCELLED]

        assert derive_run_status(statuses, cancel_requested=False) is RunStatus.CANCELLED

    def test_a_failure_still_wins_after_a_cancel_request(self) -> None:
        """A node that already failed explains the run better than 'cancelled'."""
        statuses = [RunNodeStatus.FAILED, RunNodeStatus.CANCELLED]

        assert derive_run_status(statuses, cancel_requested=True) is RunStatus.FAILED
