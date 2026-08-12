"""Durable messaging endpoints.

Read models for the inbox and the dead-letter queue, plus the one command an
operator needs: replay. Replaying is idempotent - the dead letter is claimed
with a conditional UPDATE, so a double-click cannot produce two deliveries.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status

from yuno.api.deps import CorrelationIdDep, SessionDep, SettingsDep, WorkspaceIdDep
from yuno.api.mappers import dead_letter_to_read, message_to_read
from yuno.api.schemas.base import Page
from yuno.api.schemas.messaging import DeadLetterRead, MessageRead, ReplayResult
from yuno.core.errors import NotFoundError
from yuno.db.repositories.messaging import MessagingRepository
from yuno.domain import event_types
from yuno.domain.enums import MessageStatus
from yuno.services.dispatch import SideEffects, flush
from yuno.services.events import EventService
from yuno.services.messages import MessageService

router = APIRouter(tags=["messaging"])


@router.get("/messages", response_model=Page[MessageRead], summary="List durable messages")
async def list_messages(
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    to_agent_id: Annotated[uuid.UUID | None, Query(alias="toAgentId")] = None,
    from_agent_id: Annotated[uuid.UUID | None, Query(alias="fromAgentId")] = None,
    run_id: Annotated[uuid.UUID | None, Query(alias="runId")] = None,
    message_status: Annotated[MessageStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[MessageRead]:
    service = MessageService(session, workspace_id=workspace_id)
    messages, total = await service.list_messages(
        to_agent_id=to_agent_id,
        from_agent_id=from_agent_id,
        run_id=run_id,
        status=message_status,
        limit=limit,
        offset=offset,
    )
    repository = MessagingRepository(session)
    items = [
        message_to_read(message, await repository.get_outbox_for_message(message.id))
        for message in messages
    ]
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.get("/messages/{message_id}", response_model=MessageRead, summary="Get one message")
async def get_message(
    message_id: uuid.UUID, session: SessionDep, workspace_id: WorkspaceIdDep
) -> MessageRead:
    message = await MessageService(session, workspace_id=workspace_id).get_message(message_id)
    if message is None:
        raise NotFoundError("Message not found.", details={"messageId": str(message_id)})
    outbox = await MessagingRepository(session).get_outbox_for_message(message.id)
    return message_to_read(message, outbox)


@router.get(
    "/dead-letters",
    response_model=Page[DeadLetterRead],
    summary="List messages that exhausted their delivery attempts",
)
async def list_dead_letters(
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    include_replayed: Annotated[bool, Query(alias="includeReplayed")] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[DeadLetterRead]:
    dead_letters, total = await MessageService(
        session, workspace_id=workspace_id
    ).list_dead_letters(include_replayed=include_replayed, limit=limit, offset=offset)
    return Page(
        items=[dead_letter_to_read(dead) for dead in dead_letters],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/dead-letters/{dead_letter_id}/replay",
    response_model=ReplayResult,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Replay a dead-lettered message",
)
async def replay_dead_letter(
    dead_letter_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    workspace_id: WorkspaceIdDep,
    correlation_id: CorrelationIdDep,
) -> ReplayResult:
    """Return a dead-lettered message to the outbox with a fresh attempt count.

    Claiming the dead letter and reopening the message happen in one
    transaction, and the delivery job is enqueued only after it commits - so a
    replay that crashes mid-way leaves a `pending` outbox row the sweep finds,
    never a message delivered twice.
    """
    repository = MessagingRepository(session)
    dead = await repository.get_dead_letter(workspace_id, dead_letter_id)
    if dead is None:
        raise NotFoundError("Dead letter not found.", details={"deadLetterId": str(dead_letter_id)})

    claimed = await repository.mark_replayed(dead_letter_id)
    if not claimed:
        # Already replayed. Reporting it plainly beats a second delivery.
        return ReplayResult(
            dead_letter_id=dead_letter_id, message_id=dead.message_id, replayed=False
        )

    reopened = await repository.reopen_for_replay(
        dead.message_id, max_attempts=settings.delivery_max_attempts
    )
    if not reopened:
        return ReplayResult(
            dead_letter_id=dead_letter_id, message_id=dead.message_id, replayed=False
        )

    outbox = await repository.get_outbox_for_message(dead.message_id)
    events = EventService(session)
    events.append(
        workspace_id=workspace_id,
        type=event_types.MESSAGE_REPLAYED,
        payload={"messageId": str(dead.message_id), "deadLetterId": str(dead_letter_id)},
        correlation_id=correlation_id,
    )

    effects = SideEffects()
    effects.notifications.merge(events.pending)
    if outbox is not None:
        effects.enqueue_delivery(outbox.id)

    await session.commit()
    await flush(effects)

    return ReplayResult(dead_letter_id=dead_letter_id, message_id=dead.message_id, replayed=True)


__all__ = ["router"]
