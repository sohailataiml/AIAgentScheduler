"""Workflow, version, and per-run graph repositories.

Every method that the executor calls concurrently is written as a single
conditional statement, so correctness does not depend on the caller holding a
lock:

* `resolve_edge` relies on the unique `(run, edge, iteration)` constraint, so
  two workers finishing sibling branches cannot both claim a merge is ready.
* `claim_node_budget` decrements a bounded counter in one UPDATE, so parallel
  branches cannot together overshoot `maxNodeExecutions`.
* `bump_loop` increments only while the bound allows it, so a rejection loop
  cannot exceed `maxIterations` even under a redelivered job.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.db.models.run import RunNode, WorkflowRun
from yuno.db.models.workflow import (
    ChannelOutput,
    RunEdge,
    RunLoopCounter,
    Workflow,
    WorkflowVersion,
)
from yuno.db.util import rows_affected
from yuno.domain.enums import EdgeResolution, WorkflowStatus


class WorkflowRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, workflow: Workflow) -> Workflow:
        self._session.add(workflow)
        return workflow

    async def get(self, workspace_id: uuid.UUID, workflow_id: uuid.UUID) -> Workflow | None:
        result = await self._session.execute(
            select(Workflow).where(
                Workflow.id == workflow_id, Workflow.workspace_id == workspace_id
            )
        )
        return result.scalar_one_or_none()

    async def get_by_slug(self, workspace_id: uuid.UUID, slug: str) -> Workflow | None:
        result = await self._session.execute(
            select(Workflow).where(Workflow.slug == slug, Workflow.workspace_id == workspace_id)
        )
        return result.scalar_one_or_none()

    async def list(
        self,
        workspace_id: uuid.UUID,
        *,
        include_archived: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[Workflow], int]:
        base: Select[tuple[Workflow]] = select(Workflow).where(
            Workflow.workspace_id == workspace_id
        )
        if not include_archived:
            base = base.where(Workflow.status != WorkflowStatus.ARCHIVED.value)

        total = await self._session.execute(select(func.count()).select_from(base.subquery()))
        page = await self._session.execute(
            base.order_by(Workflow.created_at.desc(), Workflow.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return page.scalars().all(), int(total.scalar_one())


class WorkflowVersionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, version: WorkflowVersion) -> WorkflowVersion:
        self._session.add(version)
        return version

    async def get(self, workspace_id: uuid.UUID, version_id: uuid.UUID) -> WorkflowVersion | None:
        result = await self._session.execute(
            select(WorkflowVersion).where(
                WorkflowVersion.id == version_id,
                WorkflowVersion.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_unscoped(self, version_id: uuid.UUID) -> WorkflowVersion | None:
        """Load a version by id alone. Used by workers, which already trust the run."""
        return await self._session.get(WorkflowVersion, version_id)

    async def list_for_workflow(
        self, workflow_id: uuid.UUID, *, limit: int = 20
    ) -> Sequence[WorkflowVersion]:
        result = await self._session.execute(
            select(WorkflowVersion)
            .where(WorkflowVersion.workflow_id == workflow_id)
            .order_by(WorkflowVersion.version.desc())
            .limit(limit)
        )
        return result.scalars().all()

    async def next_version_number(self, workflow_id: uuid.UUID) -> int:
        result = await self._session.execute(
            select(func.coalesce(func.max(WorkflowVersion.version), 0)).where(
                WorkflowVersion.workflow_id == workflow_id
            )
        )
        return int(result.scalar_one()) + 1


class RunGraphRepository:
    """Per-run graph bookkeeping: node creation, edges, loops, channel output."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # --- node executions --------------------------------------------------

    async def create_node(
        self,
        *,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        node_key: str,
        node_type: str,
        iteration: int,
        agent_id: uuid.UUID | None,
        status: str,
        node_input: dict[str, Any],
        policy_snapshot: dict[str, Any],
        max_attempts: int,
        queued_at: datetime | None,
    ) -> RunNode | None:
        """Create one node execution, or return `None` if it already exists.

        The unique `(run_id, node_key, iteration)` constraint makes this safe to
        call from two workers that both believe they are the first to reach a
        merge or to re-enter a loop.
        """
        statement = (
            insert(RunNode)
            .values(
                workspace_id=workspace_id,
                run_id=run_id,
                node_key=node_key,
                node_type=node_type,
                iteration=iteration,
                agent_id=agent_id,
                status=status,
                input_json=node_input,
                policy_snapshot_json=policy_snapshot,
                max_attempts=max_attempts,
                queued_at=queued_at,
            )
            .on_conflict_do_nothing(
                index_elements=[RunNode.run_id, RunNode.node_key, RunNode.iteration]
            )
            .returning(RunNode)
        )
        result = await self._session.execute(statement)
        return result.scalar_one_or_none()

    async def get_node(self, run_id: uuid.UUID, node_key: str, iteration: int) -> RunNode | None:
        result = await self._session.execute(
            select(RunNode).where(
                RunNode.run_id == run_id,
                RunNode.node_key == node_key,
                RunNode.iteration == iteration,
            )
        )
        return result.scalar_one_or_none()

    async def claim_node_budget(self, run_id: uuid.UUID, *, amount: int = 1) -> bool:
        """Reserve room for `amount` more node executions.

        False means `maxNodeExecutions` is exhausted; the caller fails the run
        rather than letting a runaway graph keep spawning work.
        """
        result = await self._session.execute(
            update(WorkflowRun)
            .where(
                WorkflowRun.id == run_id,
                WorkflowRun.node_execution_count + amount <= WorkflowRun.max_node_executions,
            )
            .values(node_execution_count=WorkflowRun.node_execution_count + amount)
        )
        return bool(rows_affected(result))

    # --- edges ------------------------------------------------------------

    async def resolve_edge(
        self,
        *,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        edge_id: str,
        source_key: str,
        target_key: str,
        source_iteration: int,
        target_iteration: int,
        resolution: EdgeResolution,
        source_run_node_id: uuid.UUID | None = None,
    ) -> bool:
        """Record an edge traversal. False means this source already decided it."""
        statement = (
            insert(RunEdge)
            .values(
                workspace_id=workspace_id,
                run_id=run_id,
                edge_id=edge_id,
                source_key=source_key,
                target_key=target_key,
                source_iteration=source_iteration,
                target_iteration=target_iteration,
                resolution=resolution.value,
                source_run_node_id=source_run_node_id,
            )
            .on_conflict_do_nothing(
                index_elements=[RunEdge.run_id, RunEdge.edge_id, RunEdge.source_iteration]
            )
        )
        result = await self._session.execute(statement)
        return bool(rows_affected(result))

    async def edge_resolutions(
        self, run_id: uuid.UUID, target_key: str, target_iteration: int
    ) -> dict[str, EdgeResolution]:
        """Resolutions feeding one target execution.

        An edge leaving a loop can appear once per lap; a single `taken` is
        enough to start the target, so later laps collapse into the same answer.
        """
        result = await self._session.execute(
            select(RunEdge.edge_id, RunEdge.resolution)
            .where(
                RunEdge.run_id == run_id,
                RunEdge.target_key == target_key,
                RunEdge.target_iteration == target_iteration,
            )
            .order_by(RunEdge.source_iteration)
        )
        resolved: dict[str, EdgeResolution] = {}
        for row in result:
            current = resolved.get(row.edge_id)
            if current is EdgeResolution.TAKEN:
                continue
            resolved[row.edge_id] = EdgeResolution(row.resolution)
        return resolved

    async def list_edges(self, run_id: uuid.UUID) -> Sequence[RunEdge]:
        result = await self._session.execute(
            select(RunEdge).where(RunEdge.run_id == run_id).order_by(RunEdge.created_at, RunEdge.id)
        )
        return result.scalars().all()

    # --- loops ------------------------------------------------------------

    async def bump_loop(
        self,
        *,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        loop_key: str,
        max_iterations: int,
    ) -> int | None:
        """Increment a loop counter while the bound allows it.

        Returns the new iteration, or `None` when the loop is exhausted. Both
        the insert and the increment are single statements, so a duplicate job
        delivery cannot smuggle in an extra lap.
        """
        await self._session.execute(
            insert(RunLoopCounter)
            .values(
                workspace_id=workspace_id,
                run_id=run_id,
                loop_key=loop_key,
                iteration=0,
                max_iterations=max_iterations,
            )
            .on_conflict_do_nothing(index_elements=[RunLoopCounter.run_id, RunLoopCounter.loop_key])
        )

        result = await self._session.execute(
            update(RunLoopCounter)
            .where(
                RunLoopCounter.run_id == run_id,
                RunLoopCounter.loop_key == loop_key,
                RunLoopCounter.iteration < RunLoopCounter.max_iterations,
            )
            .values(iteration=RunLoopCounter.iteration + 1)
            .returning(RunLoopCounter.iteration)
        )
        return result.scalar_one_or_none()

    async def loop_iteration(self, run_id: uuid.UUID, loop_key: str) -> int:
        """Current iteration of a loop; 0 when it has never been re-entered."""
        if not loop_key:
            return 0
        result = await self._session.execute(
            select(RunLoopCounter.iteration).where(
                RunLoopCounter.run_id == run_id, RunLoopCounter.loop_key == loop_key
            )
        )
        return int(result.scalar_one_or_none() or 0)

    async def list_loops(self, run_id: uuid.UUID) -> Sequence[RunLoopCounter]:
        result = await self._session.execute(
            select(RunLoopCounter)
            .where(RunLoopCounter.run_id == run_id)
            .order_by(RunLoopCounter.loop_key)
        )
        return result.scalars().all()

    # --- channel output ---------------------------------------------------

    async def record_channel_output(
        self,
        *,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        run_node_id: uuid.UUID,
        channel: str,
        destination: str,
        body: str,
        max_attempts: int = 5,
        now: datetime | None = None,
    ) -> ChannelOutput | None:
        """Persist an outbound message. `None` means this node already recorded one.

        Written in the same transaction as the node execution that produced it,
        and immediately due. The send itself happens afterwards, from a worker -
        which is what makes "the reply exists" independent of "the provider was
        reachable at that instant".
        """
        moment = now or datetime.now(UTC)
        statement = (
            insert(ChannelOutput)
            .values(
                workspace_id=workspace_id,
                run_id=run_id,
                run_node_id=run_node_id,
                channel=channel,
                destination=destination,
                body=body,
                # Stable across a redelivered node execution, so the run's own
                # unique constraint and this one agree on what "the same reply"
                # means.
                dedupe_key=f"{channel}:node:{run_node_id}",
                available_at=moment,
                max_attempts=max_attempts,
            )
            .on_conflict_do_nothing(
                index_elements=[ChannelOutput.run_id, ChannelOutput.run_node_id]
            )
            .returning(ChannelOutput)
        )
        result = await self._session.execute(statement)
        return result.scalar_one_or_none()

    async def list_channel_outputs(self, run_id: uuid.UUID) -> Sequence[ChannelOutput]:
        result = await self._session.execute(
            select(ChannelOutput)
            .where(ChannelOutput.run_id == run_id)
            .order_by(ChannelOutput.created_at)
        )
        return result.scalars().all()

    # --- deadlines --------------------------------------------------------

    async def find_overdue_runs(
        self, *, now: datetime | None = None, limit: int = 50
    ) -> Sequence[uuid.UUID]:
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            select(WorkflowRun.id)
            .where(
                WorkflowRun.status.in_(["pending", "running"]),
                WorkflowRun.deadline_at.is_not(None),
                WorkflowRun.deadline_at <= moment,
            )
            .order_by(WorkflowRun.deadline_at)
            .limit(limit)
        )
        return result.scalars().all()


__all__ = [
    "RunGraphRepository",
    "WorkflowRepository",
    "WorkflowVersionRepository",
]
