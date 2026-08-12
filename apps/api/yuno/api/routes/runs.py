"""Run inspection, cancellation, and retry."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status

from yuno.api.deps import SessionDep, SettingsDep, WorkspaceIdDep
from yuno.api.mappers import event_to_read, run_to_detail, run_to_read
from yuno.api.schemas.base import Page
from yuno.api.schemas.run import CancelAccepted, EventRead, RunDetail, RunRead
from yuno.api.schemas.workflow import RunAccepted
from yuno.core.errors import NotFoundError
from yuno.db.repositories.event import EventRepository
from yuno.db.repositories.run import RunRepository
from yuno.db.repositories.workflow import RunGraphRepository, WorkflowVersionRepository
from yuno.domain import event_types
from yuno.domain.enums import RunStatus
from yuno.domain.workflow import WorkflowDefinition
from yuno.services.dispatch import SideEffects, flush
from yuno.services.events import EventService
from yuno.services.workflows import WorkflowService

router = APIRouter(tags=["runs"])


@router.get("/runs", response_model=Page[RunRead], summary="List runs")
async def list_runs(
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    status_filter: Annotated[RunStatus | None, Query(alias="status")] = None,
    agent_id: Annotated[uuid.UUID | None, Query(alias="agentId")] = None,
    workflow_id: Annotated[uuid.UUID | None, Query(alias="workflowId")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[RunRead]:
    runs, total = await RunRepository(session).list_runs(
        workspace_id,
        status=status_filter,
        agent_id=agent_id,
        workflow_id=workflow_id,
        limit=limit,
        offset=offset,
    )
    return Page(items=[run_to_read(run) for run in runs], total=total, limit=limit, offset=offset)


@router.get(
    "/runs/{run_id}",
    response_model=RunDetail,
    summary="Get a run with its node executions and graph state",
)
async def get_run(
    run_id: uuid.UUID, session: SessionDep, workspace_id: WorkspaceIdDep
) -> RunDetail:
    repository = RunRepository(session)
    run = await repository.get_run(workspace_id, run_id)
    if run is None:
        raise NotFoundError("Run not found.", details={"runId": str(run_id)})

    graph = RunGraphRepository(session)
    nodes = list(await repository.list_nodes(run_id))
    edges = list(await graph.list_edges(run_id))
    loops = list(await graph.list_loops(run_id))
    outputs = list(await graph.list_channel_outputs(run_id))

    definition = None
    version_number = None
    if run.workflow_version_id is not None:
        version = await WorkflowVersionRepository(session).get(
            workspace_id, run.workflow_version_id
        )
        if version is not None:
            definition = WorkflowDefinition.model_validate(version.definition_json)
            version_number = version.version

    return run_to_detail(
        run,
        nodes,
        edges=edges,
        loops=loops,
        outputs=outputs,
        definition=definition,
        workflow_version=version_number,
        workflow_slug=run.trigger_ref.removeprefix("workflow:") or None,
    )


@router.get(
    "/runs/{run_id}/events",
    response_model=list[EventRead],
    summary="Read a run's durable event log",
    description=(
        "The same rows the SSE stream replays. Use `after` to page forward by sequence number."
    ),
)
async def list_run_events(
    run_id: uuid.UUID,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[EventRead]:
    run = await RunRepository(session).get_run(workspace_id, run_id)
    if run is None:
        raise NotFoundError("Run not found.", details={"runId": str(run_id)})

    events = await EventRepository(session).list_for_run(run_id, after_sequence=after, limit=limit)
    return [event_to_read(event) for event in events]


@router.post(
    "/runs/{run_id}/cancel",
    response_model=CancelAccepted,
    summary="Request cancellation",
    description=(
        "Cancellation is cooperative: no new nodes start, in-flight nodes are "
        "asked to stop, and late output from a lost lease is discarded."
    ),
)
async def cancel_run(
    run_id: uuid.UUID, session: SessionDep, workspace_id: WorkspaceIdDep
) -> CancelAccepted:
    repository = RunRepository(session)
    run = await repository.get_run(workspace_id, run_id)
    if run is None:
        raise NotFoundError("Run not found.", details={"runId": str(run_id)})

    requested = await repository.request_cancel(workspace_id, run_id)
    effects = SideEffects()

    if requested:
        await repository.cancel_pending_nodes(run_id)
        events = EventService(session)
        events.append(
            workspace_id=workspace_id,
            type=event_types.RUN_CANCELLED,
            payload={"runId": str(run_id), "reason": "operator_request"},
            correlation_id=run.correlation_id,
            run_id=run_id,
        )
        statuses = await repository.node_statuses(run_id)
        if all(node_status.is_terminal for node_status in statuses):
            await repository.set_run_status(
                run_id,
                expected=[RunStatus.PENDING, RunStatus.RUNNING],
                new_status=RunStatus.CANCELLED,
            )
        effects.notifications.merge(events.pending)

    await session.commit()
    await flush(effects)

    refreshed = await repository.get_run(workspace_id, run_id)
    assert refreshed is not None
    return CancelAccepted(
        run_id=run_id,
        cancel_requested=requested,
        status=RunStatus(refreshed.status),
    )


@router.post(
    "/runs/{run_id}/retry",
    response_model=RunAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry a finished run",
    description=(
        "Starts a new run from the same input against the workflow's currently "
        "published version, linked to the original. The failed attempt stays "
        "inspectable rather than being resurrected."
    ),
)
async def retry_run(
    run_id: uuid.UUID,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    settings: SettingsDep,
) -> RunAccepted:
    effects = SideEffects()
    service = WorkflowService(session, workspace_id=workspace_id)
    started = await service.retry_run(run_id, effects=effects)

    await session.commit()
    await flush(effects)

    return RunAccepted(
        run_id=started.run_id,
        workflow_id=started.workflow_id,
        workflow_version_id=started.workflow_version_id,
        version=started.version,
        status=started.status.value,
        correlation_id=started.correlation_id,
        events_url=f"{settings.api_public_url}/api/v1/events/stream?runId={started.run_id}",
    )


__all__ = ["router"]
