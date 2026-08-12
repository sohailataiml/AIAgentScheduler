"""Durable agent-to-agent messaging.

A message is written in the *same transaction* as the node execution that
produced it. That is the whole point of the transactional outbox: there is no
instant at which the turn has succeeded but the message it sent does not exist,
and none at which a message exists for a turn that was rolled back.

Enqueueing the delivery job happens after that transaction commits. If the
enqueue fails, the outbox row still says `pending` and the recovery sweep finds
it, so a Redis outage delays delivery rather than losing it.

Delivery is at-least-once and its effect is idempotent: the recipient's run is
keyed by the message id, so a redelivered job converges on the same run instead
of starting a second one.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from yuno.core.ids import new_id
from yuno.core.logging import get_logger
from yuno.db.models.agent import Agent
from yuno.db.models.messaging import AgentMessage, DeadLetter, OutboxMessage
from yuno.db.repositories.agent import AgentRepository
from yuno.db.repositories.messaging import MessagingRepository
from yuno.domain import event_types
from yuno.domain.enums import AgentStatus, MessageKind, MessageStatus, OutboxStatus
from yuno.domain.guardrails import check_message_request
from yuno.domain.policies import GuardrailPolicy
from yuno.runtimes.base import RuntimeMessageRequested
from yuno.services.events import EventService
from yuno.services.guardrails import GuardrailService

logger = get_logger("yuno.messages")

MAX_SUBJECT_CHARS = 200
MAX_PAYLOAD_CHARS = 20_000


@dataclass(frozen=True, slots=True)
class EnqueuedMessage:
    """A message that was actually written, with its outbox entry."""

    message_id: uuid.UUID
    outbox_id: uuid.UUID
    recipient_slug: str


def dedupe_key_for(execution_id: uuid.UUID, recipient_slug: str, ordinal: int) -> str:
    """The stable identity of one logical message.

    Derived from the *execution*, not from the attempt: a node execution that is
    retried after a runtime failure recomputes the same key, so the retry cannot
    send the message a second time.
    """
    return f"exec:{execution_id}:{recipient_slug}:{ordinal}"


class MessageService:
    """Writes durable messages and their outbox entries."""

    def __init__(self, session: AsyncSession, *, workspace_id: uuid.UUID) -> None:
        self._session = session
        self._workspace_id = workspace_id
        self._messages = MessagingRepository(session)
        self._agents = AgentRepository(session)

    async def enqueue_from_runtime(
        self,
        requests: Sequence[RuntimeMessageRequested],
        *,
        sender_agent_id: uuid.UUID | None,
        sender_slug: str,
        guardrails: GuardrailPolicy,
        execution_id: uuid.UUID,
        run_id: uuid.UUID | None,
        run_node_id: uuid.UUID | None,
        correlation_id: str,
        max_attempts: int,
        events: EventService | None = None,
        guardrail_service: GuardrailService | None = None,
        now: datetime | None = None,
    ) -> list[EnqueuedMessage]:
        """Persist the messages a turn asked to send, subject to guardrails.

        Requests are filtered, not trusted. A disallowed recipient is recorded
        as a guardrail decision and dropped; it never reaches the outbox, so
        nothing downstream has to re-check it.
        """
        moment = now or datetime.now(UTC)
        enqueued: list[EnqueuedMessage] = []

        for ordinal, request in enumerate(requests):
            recipient = await self._active_agent_by_slug(request.recipient_slug)
            verdict = check_message_request(
                request.recipient_slug,
                guardrails,
                sender_slug=sender_slug,
                recipient_exists=recipient is not None,
            )
            if not verdict.allowed:
                if guardrail_service is not None:
                    guardrail_service.record(
                        verdict,
                        policy=guardrails,
                        agent_id=sender_agent_id,
                        run_id=run_id,
                        run_node_id=run_node_id,
                        correlation_id=correlation_id,
                        events=events,
                    )
                continue

            assert recipient is not None  # `recipient_exists` guarded this
            written = await self._write(
                request,
                recipient=recipient,
                sender_agent_id=sender_agent_id,
                execution_id=execution_id,
                ordinal=ordinal,
                run_id=run_id,
                correlation_id=correlation_id,
                max_attempts=max_attempts,
                now=moment,
            )
            if written is None:
                # The dedupe key already exists: this execution has already sent
                # this message and the retry must not send it twice.
                continue

            enqueued.append(written)
            if events is not None:
                events.append(
                    workspace_id=self._workspace_id,
                    type=event_types.MESSAGE_ENQUEUED,
                    payload={
                        "messageId": str(written.message_id),
                        "recipientSlug": written.recipient_slug,
                        "subject": request.subject[:MAX_SUBJECT_CHARS],
                        "messageType": _message_kind(request.kind).value,
                    },
                    correlation_id=correlation_id,
                    run_id=run_id,
                    run_node_id=run_node_id,
                    agent_id=sender_agent_id,
                )
        return enqueued

    async def _write(
        self,
        request: RuntimeMessageRequested,
        *,
        recipient: Agent,
        sender_agent_id: uuid.UUID | None,
        execution_id: uuid.UUID,
        ordinal: int,
        run_id: uuid.UUID | None,
        correlation_id: str,
        max_attempts: int,
        now: datetime,
    ) -> EnqueuedMessage | None:
        message = AgentMessage(
            id=new_id(),
            workspace_id=self._workspace_id,
            workflow_run_id=run_id,
            from_execution_id=execution_id,
            from_agent_id=sender_agent_id,
            to_agent_id=recipient.id,
            message_type=_message_kind(request.kind).value,
            subject=request.subject[:MAX_SUBJECT_CHARS],
            payload_json=_bounded_payload(request.content),
            status=MessageStatus.PENDING.value,
            dedupe_key=dedupe_key_for(execution_id, request.recipient_slug, ordinal),
            correlation_id=correlation_id[:64],
            causation_id=str(execution_id),
            delivery_attempts=0,
        )
        stored = await self._messages.insert_message(message)
        if stored is None:
            return None

        entry = OutboxMessage(
            id=new_id(),
            workspace_id=self._workspace_id,
            message_id=stored.id,
            status=OutboxStatus.PENDING.value,
            available_at=now,
            attempt=0,
            max_attempts=max_attempts,
        )
        outbox = await self._messages.insert_outbox(entry)
        if outbox is None:
            # The message was inserted but its outbox row already existed. That
            # can only mean a concurrent writer got there first; theirs wins.
            existing = await self._messages.get_outbox_for_message(stored.id)
            if existing is None:
                return None
            outbox = existing

        return EnqueuedMessage(
            message_id=stored.id,
            outbox_id=outbox.id,
            recipient_slug=recipient.slug,
        )

    async def _active_agent_by_slug(self, slug: str) -> Agent | None:
        agent = await self._agents.get_by_slug(self._workspace_id, slug)
        if agent is None or agent.status != AgentStatus.ACTIVE.value:
            return None
        return agent

    # --- reads ------------------------------------------------------------

    async def list_messages(
        self,
        *,
        to_agent_id: uuid.UUID | None = None,
        from_agent_id: uuid.UUID | None = None,
        run_id: uuid.UUID | None = None,
        status: MessageStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[AgentMessage], int]:
        return await self._messages.list_messages(
            self._workspace_id,
            to_agent_id=to_agent_id,
            from_agent_id=from_agent_id,
            run_id=run_id,
            status=status,
            limit=limit,
            offset=offset,
        )

    async def get_message(self, message_id: uuid.UUID) -> AgentMessage | None:
        return await self._messages.get_message(self._workspace_id, message_id)

    async def list_dead_letters(
        self, *, include_replayed: bool = False, limit: int = 50, offset: int = 0
    ) -> tuple[Sequence[DeadLetter], int]:
        return await self._messages.list_dead_letters(
            self._workspace_id,
            include_replayed=include_replayed,
            limit=limit,
            offset=offset,
        )


def _message_kind(raw: str) -> MessageKind:
    """Normalise an untrusted kind from the runtime to a known value."""
    try:
        return MessageKind(raw)
    except ValueError:
        return MessageKind.TASK


def _bounded_payload(content: dict[str, Any]) -> dict[str, Any]:
    """Keep a message payload from becoming an unbounded row.

    Truncating here rather than rejecting keeps a chatty agent from failing an
    otherwise good turn, and the marker makes the truncation visible.
    """
    import json

    encoded = json.dumps(content, default=str)
    if len(encoded) <= MAX_PAYLOAD_CHARS:
        return content
    return {
        "truncated": True,
        "originalChars": len(encoded),
        "preview": encoded[:MAX_PAYLOAD_CHARS],
    }


__all__ = [
    "MAX_PAYLOAD_CHARS",
    "MAX_SUBJECT_CHARS",
    "EnqueuedMessage",
    "MessageService",
    "dedupe_key_for",
]
