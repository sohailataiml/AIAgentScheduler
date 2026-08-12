"""The live operations snapshot.

One query pass that answers "what is this platform doing right now": which runs
are in flight, what is queued, what has failed, what fires next, and what the
work has cost. The console renders it and refreshes on SSE rather than polling,
so the numbers move when something actually happens.

Two rules hold throughout:

* **PostgreSQL answers every question about state.** Redis is consulted only for
  liveness and queue depth - things that are genuinely about the queue itself.
  A snapshot that read run counts from Redis would go blank the moment somebody
  flushed a cache.
* **Nothing here is estimated.** A counter that cannot be answered is reported
  as unavailable rather than as zero. Zero and "I could not tell" look identical
  on a dashboard and mean opposite things.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.core.logging import get_logger
from yuno.db.models.agent import Agent, AgentSchedule
from yuno.db.models.channel import ChannelUpdate
from yuno.db.models.governance import GuardrailDecisionRecord, ScheduleOccurrence
from yuno.db.models.memory import Memory
from yuno.db.models.messaging import AgentMessage, DeadLetter, OutboxMessage
from yuno.db.models.run import RunNode, WorkflowRun
from yuno.db.models.workflow import ChannelOutput
from yuno.domain.enums import (
    AgentStatus,
    MessageStatus,
    OccurrenceStatus,
    RunNodeStatus,
    RunStatus,
)
from yuno.workers.queues import CRON_QUEUE, JOBS_QUEUE, health_check_key

logger = get_logger("yuno.operations")

RECENT_WINDOW = timedelta(hours=24)
"""How far back the throughput and cost counters look."""

ACTIVE_RUN_LIMIT = 12
UPCOMING_LIMIT = 8


@dataclass(frozen=True, slots=True)
class ActiveRun:
    """A run currently in flight, and the node it is sitting on."""

    run_id: uuid.UUID
    workflow_id: uuid.UUID | None
    status: str
    trigger_type: str
    correlation_id: str
    started_at: datetime | None
    created_at: datetime
    current_node: str = ""
    current_node_status: str = ""
    agent_name: str = ""


@dataclass(frozen=True, slots=True)
class UpcomingOccurrence:
    schedule_id: uuid.UUID
    occurrence_id: uuid.UUID
    scheduled_for: datetime
    agent_name: str = ""


@dataclass(frozen=True, slots=True)
class QueueDepth:
    """Redis queue depth. `available` distinguishes empty from unreadable."""

    name: str
    depth: int = 0
    oldest_age_seconds: float = 0.0
    available: bool = True


@dataclass(frozen=True, slots=True)
class WorkerLiveness:
    """Whether a worker process refreshed its key recently enough to be alive."""

    name: str
    alive: bool
    detail: str = ""


@dataclass(frozen=True, slots=True)
class OperationsSnapshot:
    """Everything the operations dashboard renders, in one value."""

    generated_at: datetime
    runs_by_status: dict[str, int] = field(default_factory=dict)
    active_runs: tuple[ActiveRun, ...] = field(default_factory=tuple)
    nodes_running: int = 0
    nodes_queued: int = 0
    nodes_retrying: int = 0

    messages_pending: int = 0
    outbox_by_status: dict[str, int] = field(default_factory=dict)
    dead_letters: int = 0

    channel_outputs_by_status: dict[str, int] = field(default_factory=dict)
    channel_updates_recent: int = 0
    channel_updates_rejected: int = 0

    schedules_enabled: int = 0
    upcoming: tuple[UpcomingOccurrence, ...] = field(default_factory=tuple)

    agents_active: int = 0
    memories: int = 0
    guardrail_denials: int = 0
    guardrail_redactions: int = 0

    runs_recent: int = 0
    runs_failed_recent: int = 0
    input_tokens_recent: int = 0
    output_tokens_recent: int = 0
    tool_calls_recent: int = 0
    avg_node_latency_ms: int = 0

    queues: tuple[QueueDepth, ...] = field(default_factory=tuple)
    workers: tuple[WorkerLiveness, ...] = field(default_factory=tuple)


class OperationsService:
    """Assembles the snapshot for one workspace."""

    def __init__(self, session: AsyncSession, *, workspace_id: uuid.UUID) -> None:
        self._session = session
        self._workspace_id = workspace_id

    async def snapshot(self, *, now: datetime | None = None) -> OperationsSnapshot:
        moment = now or datetime.now(UTC)
        since = moment - RECENT_WINDOW

        runs_by_status = await self._count_by(WorkflowRun.status, WorkflowRun)
        node_counts = await self._count_by(RunNode.status, RunNode)
        outbox = await self._count_by(OutboxMessage.status, OutboxMessage)
        outputs = await self._count_by(ChannelOutput.status, ChannelOutput)

        return OperationsSnapshot(
            generated_at=moment,
            runs_by_status=runs_by_status,
            active_runs=await self._active_runs(),
            nodes_running=node_counts.get(RunNodeStatus.RUNNING.value, 0),
            nodes_queued=node_counts.get(RunNodeStatus.QUEUED.value, 0),
            nodes_retrying=node_counts.get(RunNodeStatus.RETRY_WAIT.value, 0),
            messages_pending=await self._scalar_count(
                AgentMessage, AgentMessage.status == MessageStatus.PENDING.value
            ),
            outbox_by_status=outbox,
            dead_letters=await self._scalar_count(DeadLetter, DeadLetter.replayed_at.is_(None)),
            channel_outputs_by_status=outputs,
            channel_updates_recent=await self._scalar_count(
                ChannelUpdate, ChannelUpdate.received_at >= since
            ),
            channel_updates_rejected=await self._scalar_count(
                ChannelUpdate,
                ChannelUpdate.received_at >= since,
                ChannelUpdate.status == "rejected",
            ),
            schedules_enabled=await self._scalar_count(
                AgentSchedule, AgentSchedule.enabled.is_(True)
            ),
            upcoming=await self._upcoming(moment),
            agents_active=await self._scalar_count(Agent, Agent.status == AgentStatus.ACTIVE.value),
            memories=await self._scalar_count(Memory),
            guardrail_denials=await self._scalar_count(
                GuardrailDecisionRecord,
                GuardrailDecisionRecord.created_at >= since,
                GuardrailDecisionRecord.decision.in_(["block", "require_approval"]),
            ),
            guardrail_redactions=await self._scalar_count(
                GuardrailDecisionRecord,
                GuardrailDecisionRecord.created_at >= since,
                GuardrailDecisionRecord.decision == "redact",
            ),
            runs_recent=await self._scalar_count(WorkflowRun, WorkflowRun.created_at >= since),
            runs_failed_recent=await self._scalar_count(
                WorkflowRun,
                WorkflowRun.created_at >= since,
                WorkflowRun.status.in_([RunStatus.FAILED.value, RunStatus.TIMED_OUT.value]),
            ),
            **await self._usage(since),
            queues=await queue_depths(),
            workers=await worker_liveness(),
        )

    # --- helpers ----------------------------------------------------------

    async def _count_by(self, column: Any, model: Any) -> dict[str, int]:
        rows = await self._session.execute(
            select(column, func.count())
            .where(model.workspace_id == self._workspace_id)
            .group_by(column)
        )
        return {str(value): int(count) for value, count in rows}

    async def _scalar_count(self, model: Any, *conditions: Any) -> int:
        total = await self._session.scalar(
            select(func.count())
            .select_from(model)
            .where(model.workspace_id == self._workspace_id, *conditions)
        )
        return int(total or 0)

    async def _active_runs(self) -> tuple[ActiveRun, ...]:
        rows = await self._session.scalars(
            select(WorkflowRun)
            .where(
                WorkflowRun.workspace_id == self._workspace_id,
                WorkflowRun.status.in_([RunStatus.PENDING.value, RunStatus.RUNNING.value]),
            )
            .order_by(WorkflowRun.created_at.desc())
            .limit(ACTIVE_RUN_LIMIT)
        )

        active: list[ActiveRun] = []
        for run in rows:
            # The node a run is "on" is the most recently started one that has
            # not finished. A run between nodes legitimately has none, and
            # showing the last completed node instead would be a lie.
            node = await self._session.scalar(
                select(RunNode)
                .where(
                    RunNode.run_id == run.id,
                    RunNode.status.in_(
                        [
                            RunNodeStatus.RUNNING.value,
                            RunNodeStatus.QUEUED.value,
                            RunNodeStatus.RETRY_WAIT.value,
                        ]
                    ),
                )
                .order_by(RunNode.queued_at.desc().nullslast())
                .limit(1)
            )
            agent_name = ""
            if node is not None and node.agent_id is not None:
                agent = await self._session.get(Agent, node.agent_id)
                agent_name = agent.name if agent else ""

            active.append(
                ActiveRun(
                    run_id=run.id,
                    workflow_id=run.workflow_id,
                    status=run.status,
                    trigger_type=run.trigger_type,
                    correlation_id=run.correlation_id,
                    started_at=run.started_at,
                    created_at=run.created_at,
                    current_node=node.node_key if node else "",
                    current_node_status=node.status if node else "",
                    agent_name=agent_name,
                )
            )
        return tuple(active)

    async def _upcoming(self, now: datetime) -> tuple[UpcomingOccurrence, ...]:
        rows = await self._session.execute(
            select(ScheduleOccurrence, Agent.name)
            .join(AgentSchedule, AgentSchedule.id == ScheduleOccurrence.schedule_id)
            .join(Agent, Agent.id == AgentSchedule.agent_id, isouter=True)
            .where(
                ScheduleOccurrence.workspace_id == self._workspace_id,
                ScheduleOccurrence.status == OccurrenceStatus.PENDING.value,
                ScheduleOccurrence.scheduled_for >= now - timedelta(minutes=1),
            )
            .order_by(ScheduleOccurrence.scheduled_for)
            .limit(UPCOMING_LIMIT)
        )
        return tuple(
            UpcomingOccurrence(
                schedule_id=occurrence.schedule_id,
                occurrence_id=occurrence.id,
                scheduled_for=occurrence.scheduled_for,
                agent_name=name or "",
            )
            for occurrence, name in rows
        )

    async def _usage(self, since: datetime) -> dict[str, int]:
        """Token and latency totals over the recent window.

        Read from `run_nodes`, which is where the executor persisted them, so
        the figures survive a cache flush and match what the run detail shows.
        """
        row = (
            await self._session.execute(
                select(
                    func.coalesce(func.sum(RunNode.input_tokens), 0),
                    func.coalesce(func.sum(RunNode.output_tokens), 0),
                    func.coalesce(
                        func.avg(
                            func.extract("epoch", RunNode.finished_at - RunNode.started_at) * 1000
                        ),
                        0,
                    ),
                ).where(
                    RunNode.workspace_id == self._workspace_id,
                    RunNode.created_at >= since,
                    RunNode.finished_at.is_not(None),
                    RunNode.started_at.is_not(None),
                )
            )
        ).one()

        tool_calls = await self._session.scalar(
            select(func.count())
            .select_from(RunNode)
            .where(
                RunNode.workspace_id == self._workspace_id,
                RunNode.created_at >= since,
                RunNode.status == RunNodeStatus.SUCCEEDED.value,
            )
        )
        return {
            "input_tokens_recent": int(row[0] or 0),
            "output_tokens_recent": int(row[1] or 0),
            "avg_node_latency_ms": int(row[2] or 0),
            "tool_calls_recent": int(tool_calls or 0),
        }


# --- Redis-backed signals -------------------------------------------------


async def queue_depths() -> tuple[QueueDepth, ...]:
    """Depth and oldest-job age for each queue.

    `available=False` rather than a zero when Redis cannot be reached: an empty
    queue and an unreachable one look identical as a number and mean opposite
    things to whoever is reading the dashboard.
    """
    from yuno.core.redis import get_arq_pool

    results: list[QueueDepth] = []
    try:
        pool = await get_arq_pool()
    except Exception as failure:  # noqa: BLE001 - a snapshot must not raise
        logger.warning("operations.queue_unavailable", error=type(failure).__name__)
        return tuple(QueueDepth(name=queue, available=False) for queue in (JOBS_QUEUE, CRON_QUEUE))

    for queue in (JOBS_QUEUE, CRON_QUEUE):
        try:
            depth = await pool.zcard(queue)
            oldest = await pool.zrange(queue, 0, 0, withscores=True)
            age = 0.0
            if oldest:
                # ARQ scores queued jobs by their earliest run time in
                # milliseconds, so the lowest score is the oldest ready job.
                _member, score = oldest[0]
                age = max(0.0, time.time() - float(score) / 1000.0)
            results.append(QueueDepth(name=queue, depth=int(depth), oldest_age_seconds=age))
        except Exception as failure:  # noqa: BLE001
            logger.warning(
                "operations.queue_read_failed", queue=queue, error=type(failure).__name__
            )
            results.append(QueueDepth(name=queue, available=False))
    return tuple(results)


async def worker_liveness() -> tuple[WorkerLiveness, ...]:
    """Whether each worker refreshed its ARQ health key recently.

    The key carries a TTL of the refresh interval plus a second, so its mere
    presence is the liveness answer - there is no timestamp to second-guess.
    """
    from yuno.core.redis import get_arq_pool

    names = (("worker", JOBS_QUEUE), ("scheduler", CRON_QUEUE))
    try:
        pool = await get_arq_pool()
    except Exception as failure:  # noqa: BLE001
        return tuple(
            WorkerLiveness(
                name=name, alive=False, detail=f"redis unavailable: {type(failure).__name__}"
            )
            for name, _ in names
        )

    results: list[WorkerLiveness] = []
    for name, queue in names:
        try:
            value = await pool.get(health_check_key(queue))
        except Exception as failure:  # noqa: BLE001
            results.append(WorkerLiveness(name=name, alive=False, detail=type(failure).__name__))
            continue
        if value is None:
            results.append(
                WorkerLiveness(
                    name=name,
                    alive=False,
                    detail="no heartbeat in the last 15 seconds",
                )
            )
            continue
        detail = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
        results.append(WorkerLiveness(name=name, alive=True, detail=detail[:200]))
    return tuple(results)


__all__ = [
    "ACTIVE_RUN_LIMIT",
    "RECENT_WINDOW",
    "UPCOMING_LIMIT",
    "ActiveRun",
    "OperationsService",
    "OperationsSnapshot",
    "QueueDepth",
    "UpcomingOccurrence",
    "WorkerLiveness",
    "queue_depths",
    "worker_liveness",
]
