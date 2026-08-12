"""Schedule occurrence, conversation summary, and guardrail decision endpoints.

All read-only. These are the three records that answer "why did the platform do
that?" - when a schedule fired, what a conversation was compacted into, and
which rule blocked or redacted something.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from yuno.api.deps import SessionDep, WorkspaceIdDep
from yuno.api.mappers import guardrail_to_read, occurrence_to_read, summary_to_read
from yuno.api.schemas.base import Page
from yuno.api.schemas.governance import GuardrailDecisionRead, ScheduleOccurrenceRead
from yuno.api.schemas.memory import ConversationSummaryRead
from yuno.domain.enums import GuardrailDecision, GuardrailStage, OccurrenceStatus
from yuno.services.guardrails import GuardrailService
from yuno.services.memories import MemoryService
from yuno.services.schedules import ScheduleService

router = APIRouter(tags=["governance"])


@router.get(
    "/schedule-occurrences",
    response_model=Page[ScheduleOccurrenceRead],
    summary="List schedule firings",
)
async def list_occurrences(
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    schedule_id: Annotated[uuid.UUID | None, Query(alias="scheduleId")] = None,
    occurrence_status: Annotated[OccurrenceStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[ScheduleOccurrenceRead]:
    occurrences, total = await ScheduleService(session, workspace_id=workspace_id).list_occurrences(
        schedule_id=schedule_id, status=occurrence_status, limit=limit, offset=offset
    )
    return Page(
        items=[occurrence_to_read(occurrence) for occurrence in occurrences],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/conversation-summaries",
    response_model=Page[ConversationSummaryRead],
    summary="List rolling conversation summaries",
)
async def list_summaries(
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    agent_id: Annotated[uuid.UUID | None, Query(alias="agentId")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[ConversationSummaryRead]:
    summaries, total = await MemoryService(session, workspace_id=workspace_id).list_summaries(
        agent_id=agent_id, limit=limit, offset=offset
    )
    return Page(
        items=[summary_to_read(summary) for summary in summaries],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/guardrail-decisions",
    response_model=Page[GuardrailDecisionRead],
    summary="List guardrail blocks and redactions",
)
async def list_guardrail_decisions(
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    agent_id: Annotated[uuid.UUID | None, Query(alias="agentId")] = None,
    run_id: Annotated[uuid.UUID | None, Query(alias="runId")] = None,
    stage: Annotated[GuardrailStage | None, Query()] = None,
    decision: Annotated[GuardrailDecision | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[GuardrailDecisionRead]:
    records, total = await GuardrailService(session, workspace_id=workspace_id).list_decisions(
        agent_id=agent_id,
        run_id=run_id,
        stage=stage,
        decision=decision,
        limit=limit,
        offset=offset,
    )
    return Page(
        items=[guardrail_to_read(record) for record in records],
        total=total,
        limit=limit,
        offset=offset,
    )


__all__ = ["router"]
