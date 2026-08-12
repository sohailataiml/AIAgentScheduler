"""Run and run-node repository.

Every node state change is a conditional UPDATE that names the expected current
status and, where a lease is involved, the expected lease token. That is what
makes duplicate job delivery and stale workers harmless: the second writer
matches zero rows and the caller treats it as a no-op.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.db.models.run import RunNode, WorkflowRun
from yuno.db.util import rows_affected
from yuno.domain.enums import RunNodeStatus, RunStatus


class RunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # --- runs -------------------------------------------------------------

    def add_run(self, run: WorkflowRun) -> WorkflowRun:
        self._session.add(run)
        return run

    async def get_run_unscoped(self, run_id: uuid.UUID) -> WorkflowRun | None:
        """Load a run by id alone. Used by sweepers, which act workspace-wide."""
        return await self._session.get(WorkflowRun, run_id)

    async def get_run(self, workspace_id: uuid.UUID, run_id: uuid.UUID) -> WorkflowRun | None:
        result = await self._session.execute(
            select(WorkflowRun).where(
                WorkflowRun.id == run_id, WorkflowRun.workspace_id == workspace_id
            )
        )
        return result.scalar_one_or_none()

    async def list_runs(
        self,
        workspace_id: uuid.UUID,
        *,
        status: RunStatus | None = None,
        agent_id: uuid.UUID | None = None,
        workflow_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[WorkflowRun], int]:
        base: Select[tuple[WorkflowRun]] = select(WorkflowRun).where(
            WorkflowRun.workspace_id == workspace_id
        )
        if status is not None:
            base = base.where(WorkflowRun.status == status.value)
        if agent_id is not None:
            base = base.where(WorkflowRun.agent_id == agent_id)
        if workflow_id is not None:
            base = base.where(WorkflowRun.workflow_id == workflow_id)

        total_result = await self._session.execute(
            select(func.count()).select_from(base.subquery())
        )
        page = await self._session.execute(
            base.order_by(WorkflowRun.created_at.desc(), WorkflowRun.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return page.scalars().all(), int(total_result.scalar_one())

    async def set_run_status(
        self,
        run_id: uuid.UUID,
        *,
        expected: Sequence[RunStatus],
        new_status: RunStatus,
        output: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Conditionally move a run. Returns False when another writer won."""
        moment = now or datetime.now(UTC)
        values: dict[str, Any] = {"status": new_status.value, "updated_at": moment}
        if new_status is RunStatus.RUNNING:
            values["started_at"] = moment
        if new_status.is_terminal:
            values["finished_at"] = moment
        if output is not None:
            values["output_json"] = output
        if error_code is not None:
            values["error_code"] = error_code
            values["error_message"] = error_message

        result = await self._session.execute(
            update(WorkflowRun)
            .where(
                WorkflowRun.id == run_id,
                WorkflowRun.status.in_([status.value for status in expected]),
            )
            .values(**values)
        )
        return bool(rows_affected(result))

    async def request_cancel(self, workspace_id: uuid.UUID, run_id: uuid.UUID) -> bool:
        """Cooperative cancellation: mark intent, let workers observe it."""
        result = await self._session.execute(
            update(WorkflowRun)
            .where(
                WorkflowRun.id == run_id,
                WorkflowRun.workspace_id == workspace_id,
                WorkflowRun.status.in_([RunStatus.PENDING.value, RunStatus.RUNNING.value]),
                WorkflowRun.cancel_requested_at.is_(None),
            )
            .values(cancel_requested_at=datetime.now(UTC))
        )
        return bool(rows_affected(result))

    # --- nodes ------------------------------------------------------------

    def add_node(self, node: RunNode) -> RunNode:
        self._session.add(node)
        return node

    async def get_node(self, run_node_id: uuid.UUID) -> RunNode | None:
        return await self._session.get(RunNode, run_node_id)

    async def list_nodes(self, run_id: uuid.UUID) -> Sequence[RunNode]:
        result = await self._session.execute(
            select(RunNode)
            .where(RunNode.run_id == run_id)
            .order_by(RunNode.iteration, RunNode.created_at, RunNode.id)
        )
        return result.scalars().all()

    async def node_statuses(self, run_id: uuid.UUID) -> list[RunNodeStatus]:
        result = await self._session.execute(select(RunNode.status).where(RunNode.run_id == run_id))
        return [RunNodeStatus(value) for value in result.scalars().all()]

    async def mark_queued(self, run_node_id: uuid.UUID, *, now: datetime | None = None) -> bool:
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            update(RunNode)
            .where(
                RunNode.id == run_node_id,
                RunNode.status.in_([RunNodeStatus.PENDING.value, RunNodeStatus.RETRY_WAIT.value]),
            )
            .values(status=RunNodeStatus.QUEUED.value, queued_at=moment, updated_at=moment)
        )
        return bool(rows_affected(result))

    async def claim(
        self,
        run_node_id: uuid.UUID,
        *,
        lease_token: uuid.UUID,
        lease_seconds: int,
        now: datetime | None = None,
    ) -> RunNode | None:
        """Atomically take ownership of a node.

        Returns `None` when the node is already terminal, already claimed by a
        live lease, or not yet available after a backoff - all of which make a
        redelivered job a safe no-op.
        """
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            update(RunNode)
            .where(
                RunNode.id == run_node_id,
                RunNode.status.in_([RunNodeStatus.QUEUED.value, RunNodeStatus.RETRY_WAIT.value]),
                (RunNode.available_at.is_(None)) | (RunNode.available_at <= moment),
            )
            .values(
                status=RunNodeStatus.RUNNING.value,
                lease_token=lease_token,
                lease_expires_at=moment + timedelta(seconds=lease_seconds),
                attempt=RunNode.attempt + 1,
                started_at=func.coalesce(RunNode.started_at, moment),
                updated_at=moment,
            )
            .returning(RunNode)
        )
        return result.scalar_one_or_none()

    async def heartbeat(
        self,
        run_node_id: uuid.UUID,
        *,
        lease_token: uuid.UUID,
        lease_seconds: int,
        now: datetime | None = None,
    ) -> bool:
        """Extend a lease during a long turn. False means the lease was lost."""
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            update(RunNode)
            .where(
                RunNode.id == run_node_id,
                RunNode.status == RunNodeStatus.RUNNING.value,
                RunNode.lease_token == lease_token,
            )
            .values(lease_expires_at=moment + timedelta(seconds=lease_seconds), updated_at=moment)
        )
        return bool(rows_affected(result))

    async def complete(
        self,
        run_node_id: uuid.UUID,
        *,
        lease_token: uuid.UUID,
        output: dict[str, Any],
        input_tokens: int = 0,
        output_tokens: int = 0,
        now: datetime | None = None,
    ) -> bool:
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            update(RunNode)
            .where(
                RunNode.id == run_node_id,
                RunNode.status == RunNodeStatus.RUNNING.value,
                RunNode.lease_token == lease_token,
            )
            .values(
                status=RunNodeStatus.SUCCEEDED.value,
                output_json=output,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                finished_at=moment,
                lease_token=None,
                lease_expires_at=None,
                error_code=None,
                error_message=None,
                updated_at=moment,
            )
        )
        return bool(rows_affected(result))

    async def fail(
        self,
        run_node_id: uuid.UUID,
        *,
        lease_token: uuid.UUID,
        status: RunNodeStatus,
        error_code: str,
        error_message: str,
        available_at: datetime | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Move a running node to `retry_wait` or to a terminal failure."""
        moment = now or datetime.now(UTC)
        values: dict[str, Any] = {
            "status": status.value,
            "error_code": error_code,
            "error_message": error_message,
            "lease_token": None,
            "lease_expires_at": None,
            "available_at": available_at,
            "updated_at": moment,
        }
        if status.is_terminal:
            values["finished_at"] = moment

        result = await self._session.execute(
            update(RunNode)
            .where(
                RunNode.id == run_node_id,
                RunNode.status == RunNodeStatus.RUNNING.value,
                RunNode.lease_token == lease_token,
            )
            .values(**values)
        )
        return bool(rows_affected(result))

    async def cancel_pending_nodes(self, run_id: uuid.UUID, *, now: datetime | None = None) -> int:
        """Cancel nodes that have not started. Running nodes finish on their own."""
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            update(RunNode)
            .where(
                RunNode.run_id == run_id,
                RunNode.status.in_(
                    [
                        RunNodeStatus.PENDING.value,
                        RunNodeStatus.QUEUED.value,
                        RunNodeStatus.RETRY_WAIT.value,
                    ]
                ),
            )
            .values(
                status=RunNodeStatus.CANCELLED.value,
                finished_at=moment,
                lease_token=None,
                lease_expires_at=None,
                updated_at=moment,
            )
        )
        return rows_affected(result)

    # --- recovery ---------------------------------------------------------

    async def reclaim_expired_leases(
        self, *, now: datetime | None = None, limit: int = 100
    ) -> Sequence[uuid.UUID]:
        """Return abandoned nodes to the queue.

        A worker that died mid-turn leaves a `running` row whose lease expired.
        Clearing the token first means the original worker's completion will no
        longer match, so it cannot commit late.
        """
        moment = now or datetime.now(UTC)
        candidates = await self._session.execute(
            select(RunNode.id)
            .where(
                RunNode.status == RunNodeStatus.RUNNING.value,
                RunNode.lease_expires_at.is_not(None),
                RunNode.lease_expires_at <= moment,
            )
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        node_ids = list(candidates.scalars().all())
        if not node_ids:
            return []

        await self._session.execute(
            update(RunNode)
            .where(RunNode.id.in_(node_ids))
            .values(
                status=RunNodeStatus.QUEUED.value,
                lease_token=None,
                lease_expires_at=None,
                updated_at=moment,
            )
        )
        return node_ids

    async def find_unstarted_queued_nodes(
        self, *, older_than: datetime, limit: int = 100
    ) -> Sequence[uuid.UUID]:
        """Queued rows whose enqueue never reached Redis, for the recovery sweep."""
        result = await self._session.execute(
            select(RunNode.id)
            .where(
                RunNode.status == RunNodeStatus.QUEUED.value,
                RunNode.queued_at.is_not(None),
                RunNode.queued_at <= older_than,
            )
            .order_by(RunNode.queued_at)
            .limit(limit)
        )
        return result.scalars().all()

    async def find_due_retries(
        self, *, now: datetime | None = None, limit: int = 100
    ) -> Sequence[uuid.UUID]:
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            select(RunNode.id)
            .where(
                RunNode.status == RunNodeStatus.RETRY_WAIT.value,
                RunNode.available_at.is_not(None),
                RunNode.available_at <= moment,
            )
            .order_by(RunNode.available_at)
            .limit(limit)
        )
        return result.scalars().all()


__all__ = ["RunRepository"]
