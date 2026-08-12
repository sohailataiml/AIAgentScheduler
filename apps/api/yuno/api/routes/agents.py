"""Agent, schedule, and memory endpoints.

Every command is validated and persisted here and nothing waits for an agent
turn: `POST /agents/{id}/test-turn` returns 202 with a run reference and the SSE
URL to follow.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query, Response, status

from yuno.api.deps import CorrelationIdDep, SessionDep, SettingsDep, WorkspaceIdDep
from yuno.api.mappers import agent_to_read, memory_to_read, schedule_to_read
from yuno.api.schemas.agent import (
    AgentCreate,
    AgentRead,
    AgentUpdate,
    TestTurnAccepted,
    TestTurnRequest,
)
from yuno.api.schemas.base import Page
from yuno.api.schemas.memory import MemoryCreate, MemoryRead
from yuno.api.schemas.schedule import ScheduleCreate, ScheduleRead, ScheduleUpdate
from yuno.core.errors import ConflictError, IdempotencyConflictError
from yuno.db.repositories.idempotency import IdempotencyRepository, hash_request
from yuno.domain.enums import AgentStatus, MemoryKind, MemoryScope
from yuno.services.agents import AgentService
from yuno.services.dispatch import SideEffects, flush
from yuno.services.memories import MemoryService
from yuno.services.schedules import MAX_SCHEDULES_PER_AGENT, ScheduleService

router = APIRouter(tags=["agents"])

TEST_TURN_SCOPE = "agent_test_turn"


# --- agents ---------------------------------------------------------------


@router.get("/agents", response_model=Page[AgentRead], summary="List agents")
async def list_agents(
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    status_filter: Annotated[AgentStatus | None, Query(alias="status")] = None,
    include_archived: Annotated[bool, Query(alias="includeArchived")] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[AgentRead]:
    service = AgentService(session, workspace_id=workspace_id)
    agents, total = await service.list(
        status=status_filter, include_archived=include_archived, limit=limit, offset=offset
    )
    return Page(
        items=[agent_to_read(agent) for agent in agents],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/agents",
    response_model=AgentRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create an agent",
)
async def create_agent(
    payload: AgentCreate, session: SessionDep, workspace_id: WorkspaceIdDep
) -> AgentRead:
    service = AgentService(session, workspace_id=workspace_id)
    agent = await service.create(payload)
    await session.commit()
    return agent_to_read(agent)


@router.get("/agents/{agent_id}", response_model=AgentRead, summary="Get an agent")
async def get_agent(
    agent_id: uuid.UUID, session: SessionDep, workspace_id: WorkspaceIdDep
) -> AgentRead:
    service = AgentService(session, workspace_id=workspace_id)
    return agent_to_read(await service.get(agent_id))


@router.patch("/agents/{agent_id}", response_model=AgentRead, summary="Update an agent")
async def update_agent(
    agent_id: uuid.UUID,
    payload: AgentUpdate,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
) -> AgentRead:
    service = AgentService(session, workspace_id=workspace_id)
    agent = await service.update(agent_id, payload)
    await session.commit()
    return agent_to_read(agent)


@router.delete(
    "/agents/{agent_id}",
    response_model=AgentRead,
    summary="Archive an agent",
    description="Soft delete. Runs, events, and memories stay inspectable.",
)
async def archive_agent(
    agent_id: uuid.UUID, session: SessionDep, workspace_id: WorkspaceIdDep
) -> AgentRead:
    service = AgentService(session, workspace_id=workspace_id)
    agent = await service.archive(agent_id)
    await session.commit()
    return agent_to_read(agent)


@router.post(
    "/agents/{agent_id}/test-turn",
    response_model=TestTurnAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Run one turn asynchronously",
    description=(
        "Persists a run and its node, then enqueues execution. Send an "
        "`Idempotency-Key` header to make a retried request safe."
    ),
)
async def start_test_turn(
    agent_id: uuid.UUID,
    payload: TestTurnRequest,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    correlation_id: CorrelationIdDep,
    settings: SettingsDep,
    response: Response,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> TestTurnAccepted:
    idempotency = IdempotencyRepository(session)
    request_hash = hash_request(
        {"agentId": str(agent_id), **payload.model_dump(mode="json", by_alias=True)}
    )

    if idempotency_key:
        existing = await idempotency.get(workspace_id, TEST_TURN_SCOPE, idempotency_key)
        if existing is not None:
            if existing.request_hash != request_hash:
                raise IdempotencyConflictError(
                    "This Idempotency-Key was already used with a different request body.",
                    details={"idempotencyKey": idempotency_key},
                )
            response.status_code = existing.status_code
            return TestTurnAccepted.model_validate(existing.response_json)

    effects = SideEffects()
    service = AgentService(session, workspace_id=workspace_id)
    started = await service.start_test_turn(
        agent_id,
        input_text=payload.input,
        context=payload.context,
        correlation_id=correlation_id or None,
        effects=effects,
    )

    accepted = TestTurnAccepted(
        run_id=started.run_id,
        run_node_id=started.run_node_id,
        agent_id=started.agent_id,
        status=started.status.value,
        correlation_id=started.correlation_id,
        events_url=f"{settings.api_public_url}/api/v1/events/stream?runId={started.run_id}",
    )

    if idempotency_key:
        claimed = await idempotency.claim(
            workspace_id=workspace_id,
            scope=TEST_TURN_SCOPE,
            key=idempotency_key,
            request_hash=request_hash,
            response=accepted.model_dump(mode="json", by_alias=True),
            status_code=status.HTTP_202_ACCEPTED,
        )
        if not claimed:
            # Another request won the race with the same key; roll back and
            # return whatever it recorded rather than starting a second run.
            await session.rollback()
            winner = await idempotency.get(workspace_id, TEST_TURN_SCOPE, idempotency_key)
            if winner is None:  # pragma: no cover - the row cannot vanish
                raise ConflictError("Concurrent request with the same Idempotency-Key.")
            if winner.request_hash != request_hash:
                raise IdempotencyConflictError(
                    "This Idempotency-Key was already used with a different request body.",
                    details={"idempotencyKey": idempotency_key},
                )
            return TestTurnAccepted.model_validate(winner.response_json)

    # Commit first: the queue must never learn about work the database has not
    # durably recorded.
    await session.commit()
    await flush(effects)
    return accepted


# --- schedules ------------------------------------------------------------


@router.get(
    "/schedules",
    response_model=list[ScheduleRead],
    summary="List every schedule in the workspace",
)
async def list_all_schedules(
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    enabled_only: Annotated[bool, Query(alias="enabledOnly")] = False,
) -> list[ScheduleRead]:
    schedules = await ScheduleService(session, workspace_id=workspace_id).list_all(
        enabled_only=enabled_only
    )
    return [schedule_to_read(schedule) for schedule in schedules]


@router.get(
    "/agents/{agent_id}/schedules",
    response_model=list[ScheduleRead],
    summary="List an agent's schedules",
)
async def list_schedules(
    agent_id: uuid.UUID, session: SessionDep, workspace_id: WorkspaceIdDep
) -> list[ScheduleRead]:
    await AgentService(session, workspace_id=workspace_id).get(agent_id)
    schedules = await ScheduleService(session, workspace_id=workspace_id).list_for_agent(agent_id)
    return [schedule_to_read(schedule) for schedule in schedules]


@router.post(
    "/agents/{agent_id}/schedules",
    response_model=ScheduleRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create a schedule",
)
async def create_schedule(
    agent_id: uuid.UUID,
    payload: ScheduleCreate,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
) -> ScheduleRead:
    await AgentService(session, workspace_id=workspace_id).get(agent_id)
    service = ScheduleService(session, workspace_id=workspace_id)

    existing = await service.list_for_agent(agent_id)
    if len(existing) >= MAX_SCHEDULES_PER_AGENT:
        raise ConflictError(
            f"An agent may have at most {MAX_SCHEDULES_PER_AGENT} schedules.",
            details={"limit": MAX_SCHEDULES_PER_AGENT},
        )

    schedule = await service.create(agent_id, payload)
    await session.commit()
    return schedule_to_read(schedule)


@router.patch("/schedules/{schedule_id}", response_model=ScheduleRead, summary="Update a schedule")
async def update_schedule(
    schedule_id: uuid.UUID,
    payload: ScheduleUpdate,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
) -> ScheduleRead:
    service = ScheduleService(session, workspace_id=workspace_id)
    schedule = await service.update(schedule_id, payload)
    await session.commit()
    return schedule_to_read(schedule)


@router.delete(
    "/schedules/{schedule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a schedule",
)
async def delete_schedule(
    schedule_id: uuid.UUID, session: SessionDep, workspace_id: WorkspaceIdDep
) -> Response:
    await ScheduleService(session, workspace_id=workspace_id).delete(schedule_id)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- memories -------------------------------------------------------------


@router.get(
    "/agents/{agent_id}/memories",
    response_model=Page[MemoryRead],
    summary="List an agent's memories",
)
async def list_memories(
    agent_id: uuid.UUID,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    scope: Annotated[MemoryScope | None, Query()] = None,
    kind: Annotated[MemoryKind | None, Query()] = None,
    conversation_id: Annotated[str | None, Query(alias="conversationId")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[MemoryRead]:
    await AgentService(session, workspace_id=workspace_id).get(agent_id)
    memories, total = await MemoryService(session, workspace_id=workspace_id).list_for_agent(
        agent_id,
        scope=scope,
        kind=kind,
        conversation_id=conversation_id,
        limit=limit,
        offset=offset,
    )
    return Page(
        items=[memory_to_read(memory) for memory in memories],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/agents/{agent_id}/memories",
    response_model=MemoryRead,
    status_code=status.HTTP_201_CREATED,
    summary="Add a memory",
)
async def create_memory(
    agent_id: uuid.UUID,
    payload: MemoryCreate,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
) -> MemoryRead:
    await AgentService(session, workspace_id=workspace_id).get(agent_id)
    memory = await MemoryService(session, workspace_id=workspace_id).create(agent_id, payload)
    await session.commit()
    return memory_to_read(memory)


@router.delete(
    "/memories/{memory_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a memory",
)
async def delete_memory(
    memory_id: uuid.UUID, session: SessionDep, workspace_id: WorkspaceIdDep
) -> Response:
    await MemoryService(session, workspace_id=workspace_id).delete(memory_id)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


__all__ = ["TEST_TURN_SCOPE", "router"]
