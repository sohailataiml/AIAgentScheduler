"""Operations dashboard endpoint.

One snapshot, refreshed by the console when the workspace event stream says
something changed. Deliberately a single call rather than a dozen: a dashboard
assembled from twelve requests shows twelve moments in time, and the numbers
disagree with each other in ways that look like bugs.
"""

from __future__ import annotations

from fastapi import APIRouter

from yuno.api.deps import SessionDep, WorkspaceIdDep
from yuno.api.schemas.operations import (
    ActiveRunRead,
    OperationsSnapshotRead,
    QueueDepthRead,
    UpcomingOccurrenceRead,
    WorkerLivenessRead,
)
from yuno.services.operations import OperationsService

router = APIRouter(tags=["operations"])


@router.get(
    "/operations/snapshot",
    response_model=OperationsSnapshotRead,
    summary="Live platform state",
    description=(
        "Runs in flight, queue depths, delivery backlog, upcoming schedules, "
        "guardrail activity, and recent usage. State comes from PostgreSQL; "
        "Redis is consulted only for queue depth and worker liveness."
    ),
)
async def operations_snapshot(
    session: SessionDep, workspace_id: WorkspaceIdDep
) -> OperationsSnapshotRead:
    snapshot = await OperationsService(session, workspace_id=workspace_id).snapshot()

    return OperationsSnapshotRead(
        generated_at=snapshot.generated_at,
        runs_by_status=snapshot.runs_by_status,
        active_runs=[
            ActiveRunRead(
                run_id=run.run_id,
                workflow_id=run.workflow_id,
                status=run.status,
                trigger_type=run.trigger_type,
                correlation_id=run.correlation_id,
                current_node=run.current_node,
                current_node_status=run.current_node_status,
                agent_name=run.agent_name,
                started_at=run.started_at,
                created_at=run.created_at,
            )
            for run in snapshot.active_runs
        ],
        nodes_running=snapshot.nodes_running,
        nodes_queued=snapshot.nodes_queued,
        nodes_retrying=snapshot.nodes_retrying,
        messages_pending=snapshot.messages_pending,
        outbox_by_status=snapshot.outbox_by_status,
        dead_letters=snapshot.dead_letters,
        channel_outputs_by_status=snapshot.channel_outputs_by_status,
        channel_updates_recent=snapshot.channel_updates_recent,
        channel_updates_rejected=snapshot.channel_updates_rejected,
        schedules_enabled=snapshot.schedules_enabled,
        upcoming=[
            UpcomingOccurrenceRead(
                schedule_id=item.schedule_id,
                occurrence_id=item.occurrence_id,
                scheduled_for=item.scheduled_for,
                agent_name=item.agent_name,
            )
            for item in snapshot.upcoming
        ],
        agents_active=snapshot.agents_active,
        memories=snapshot.memories,
        guardrail_denials=snapshot.guardrail_denials,
        guardrail_redactions=snapshot.guardrail_redactions,
        runs_recent=snapshot.runs_recent,
        runs_failed_recent=snapshot.runs_failed_recent,
        input_tokens_recent=snapshot.input_tokens_recent,
        output_tokens_recent=snapshot.output_tokens_recent,
        tool_calls_recent=snapshot.tool_calls_recent,
        avg_node_latency_ms=snapshot.avg_node_latency_ms,
        queues=[
            QueueDepthRead(
                name=queue.name,
                depth=queue.depth,
                oldest_age_seconds=queue.oldest_age_seconds,
                available=queue.available,
            )
            for queue in snapshot.queues
        ],
        workers=[
            WorkerLivenessRead(name=worker.name, alive=worker.alive, detail=worker.detail)
            for worker in snapshot.workers
        ],
    )


__all__ = ["router"]
