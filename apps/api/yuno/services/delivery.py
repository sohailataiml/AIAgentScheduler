"""Delivering durable messages.

Delivering a message means starting a run for the recipient agent with the
message as its input. Two properties make that safe under at-least-once queue
delivery:

1. The outbox entry is claimed with a conditional UPDATE that sets a lease, so
   only one worker delivers at a time and a dead worker's lease expires back
   into the queue.
2. The *effect* is guarded independently of the lease. The message's own
   `pending -> delivered` transition happens in the same transaction as the run
   it creates, and only matches while the message is still pending. A second
   worker that somehow got past the lease takes a row lock on the message,
   waits, then matches zero rows and creates nothing.

The second guarantee is the one that matters: leases reduce duplicate work, but
the conditional transition is what makes duplicate work harmless.

Attempts are counted in PostgreSQL, not in the queue. When they are exhausted
the message is dead-lettered with a snapshot of what failed, and an operator can
replay it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from yuno.core.ids import new_id
from yuno.core.logging import get_logger
from yuno.db.models.messaging import AgentMessage, DeadLetter, OutboxMessage
from yuno.db.models.run import RunNode, WorkflowRun
from yuno.db.repositories.agent import AgentRepository
from yuno.db.repositories.messaging import MessagingRepository
from yuno.db.repositories.run import RunRepository
from yuno.domain import event_types
from yuno.domain.backoff import next_attempt_at
from yuno.domain.enums import (
    AgentStatus,
    NodeType,
    OutboxStatus,
    RunNodeStatus,
    RunStatus,
    TriggerType,
)
from yuno.services.agents import policies_of
from yuno.services.events import EventService, PendingNotifications

logger = get_logger("yuno.delivery")

DELIVERY_NODE_KEY = "inbox"


class DeliveryError(Exception):
    """A delivery attempt failed. `retryable` decides backoff vs dead-letter."""

    def __init__(self, reason: str, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.reason = reason
        self.detail = message
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class DeliveryOutcome:
    """What one attempt did, for the worker's logs and the caller's decision."""

    status: str  # "delivered" | "retry" | "dead_letter" | "skipped"
    message_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    run_node_id: uuid.UUID | None = None
    reason: str = ""


class DeliveryService:
    """One delivery attempt for one outbox entry."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        lease_owner: uuid.UUID,
        lease_seconds: int,
    ) -> None:
        self._session = session
        self._lease_owner = lease_owner
        self._lease_seconds = lease_seconds
        self._messaging = MessagingRepository(session)
        self._runs = RunRepository(session)
        self._agents = AgentRepository(session)
        # Collected here and flushed by the caller after commit, so nothing is
        # broadcast for a transaction that later rolled back.
        self.pending = PendingNotifications()

    async def attempt(
        self, outbox_id: uuid.UUID, *, now: datetime | None = None
    ) -> DeliveryOutcome:
        """Claim, deliver, and settle one outbox entry.

        Everything runs in the caller's transaction so the claim, the run, and
        the settle commit together. A redelivered job that loses the claim
        returns `skipped` and writes nothing.
        """
        moment = now or datetime.now(UTC)
        entry = await self._messaging.claim_outbox(
            outbox_id,
            lease_owner=self._lease_owner,
            lease_seconds=self._lease_seconds,
            now=moment,
        )
        if entry is None:
            return DeliveryOutcome(status="skipped", reason="not_claimable")

        message = await self._session.get(AgentMessage, entry.message_id)
        if message is None:
            # The message was deleted under us; there is nothing to deliver and
            # nothing to retry.
            await self._messaging.settle_outbox(
                entry.id,
                lease_owner=self._lease_owner,
                status=OutboxStatus.DEAD_LETTER,
                error="message no longer exists",
                now=moment,
            )
            return DeliveryOutcome(status="skipped", reason="message_missing")

        events = EventService(self._session)
        try:
            started = await self._deliver(message, now=moment)
        except DeliveryError as failure:
            return await self._fail(entry, message, failure, events=events, now=moment)

        if started is None:
            # The message was already delivered by someone else. Settle the
            # outbox so it stops being retried, and create nothing.
            await self._messaging.settle_outbox(
                entry.id,
                lease_owner=self._lease_owner,
                status=OutboxStatus.DELIVERED,
                now=moment,
            )
            return DeliveryOutcome(
                status="skipped", message_id=message.id, reason="already_delivered"
            )

        run, node = started
        await self._messaging.settle_outbox(
            entry.id,
            lease_owner=self._lease_owner,
            status=OutboxStatus.DELIVERED,
            now=moment,
        )
        events.append(
            workspace_id=message.workspace_id,
            type=event_types.MESSAGE_DELIVERED,
            payload={
                "messageId": str(message.id),
                "runId": str(run.id),
                "attempt": entry.attempt,
            },
            correlation_id=message.correlation_id,
            run_id=run.id,
            agent_id=message.to_agent_id,
        )
        self.pending.merge(events.pending)
        return DeliveryOutcome(
            status="delivered", message_id=message.id, run_id=run.id, run_node_id=node.id
        )

    # --- the effect -------------------------------------------------------

    async def _deliver(
        self, message: AgentMessage, *, now: datetime
    ) -> tuple[WorkflowRun, RunNode] | None:
        """Start the recipient's run, exactly once.

        The `pending -> delivered` transition runs *first* so it takes the row
        lock before any run is created. A concurrent attempt blocks here, then
        matches zero rows and returns without inserting anything.
        """
        recipient = await self._agents.get(message.workspace_id, message.to_agent_id)
        if recipient is None:
            raise DeliveryError(
                "recipient_missing",
                "The recipient agent no longer exists.",
                retryable=False,
            )
        if recipient.status != AgentStatus.ACTIVE.value:
            raise DeliveryError(
                "recipient_inactive",
                f"The recipient agent is {recipient.status}, not active.",
                retryable=True,
            )

        run_id = new_id()
        won = await self._messaging.mark_message_delivered(
            message.id, delivered_run_id=run_id, now=now
        )
        if not won:
            return None

        policies = policies_of(recipient)
        input_text = _render_message(message)
        run_input: dict[str, Any] = {
            "input": input_text,
            "context": {
                "messageId": str(message.id),
                "messageType": message.message_type,
                "subject": message.subject,
                "fromAgentId": str(message.from_agent_id) if message.from_agent_id else "",
            },
            "message": message.payload_json,
        }

        run = WorkflowRun(
            id=run_id,
            workspace_id=message.workspace_id,
            workflow_version_id=None,
            agent_id=recipient.id,
            trigger_type=TriggerType.MESSAGE.value,
            trigger_ref=f"message:{message.id}",
            input_json=run_input,
            status=RunStatus.PENDING.value,
            correlation_id=message.correlation_id,
            deadline_at=now + timedelta(seconds=policies.runtime.timeout_seconds),
        )
        self._runs.add_run(run)
        # `run_nodes.run_id` is a real foreign key and SQLAlchemy only orders
        # inserts across mappers linked by a relationship, so the run has to be
        # flushed before its node.
        await self._session.flush()

        node = RunNode(
            id=new_id(),
            workspace_id=message.workspace_id,
            run_id=run.id,
            agent_id=recipient.id,
            node_key=DELIVERY_NODE_KEY,
            node_type=NodeType.AGENT.value,
            iteration=0,
            status=RunNodeStatus.QUEUED.value,
            input_json=run_input,
            policy_snapshot_json=policies.model_dump(mode="json"),
            max_attempts=policies.runtime.max_attempts,
            queued_at=now,
            execution_id=new_id(),
        )
        self._runs.add_node(node)
        await self._session.flush()
        return run, node

    # --- failure ----------------------------------------------------------

    async def _fail(
        self,
        entry: OutboxMessage,
        message: AgentMessage,
        failure: DeliveryError,
        *,
        events: EventService,
        now: datetime,
    ) -> DeliveryOutcome:
        await self._messaging.record_message_attempt(message.id, error=failure.detail, now=now)
        exhausted = not failure.retryable or entry.attempt >= entry.max_attempts

        if not exhausted:
            available_at = next_attempt_at(entry.attempt, now=now)
            await self._messaging.settle_outbox(
                entry.id,
                lease_owner=self._lease_owner,
                status=OutboxStatus.RETRY_WAIT,
                available_at=available_at,
                error=failure.detail,
                now=now,
            )
            events.append(
                workspace_id=message.workspace_id,
                type=event_types.MESSAGE_DELIVERY_FAILED,
                payload={
                    "messageId": str(message.id),
                    "attempt": entry.attempt,
                    "maxAttempts": entry.max_attempts,
                    "reason": failure.reason,
                    "retryAt": available_at.isoformat(),
                },
                correlation_id=message.correlation_id,
                agent_id=message.to_agent_id,
            )
            self.pending.merge(events.pending)
            return DeliveryOutcome(status="retry", message_id=message.id, reason=failure.reason)

        await self._messaging.settle_outbox(
            entry.id,
            lease_owner=self._lease_owner,
            status=OutboxStatus.DEAD_LETTER,
            error=failure.detail,
            now=now,
        )
        await self._messaging.mark_message_dead(message.id, now=now)
        await self._messaging.insert_dead_letter(
            DeadLetter(
                id=new_id(),
                workspace_id=message.workspace_id,
                message_id=message.id,
                reason=failure.reason[:64],
                detail=failure.detail,
                payload_snapshot={
                    "subject": message.subject,
                    "messageType": message.message_type,
                    "toAgentId": str(message.to_agent_id),
                    "payload": message.payload_json,
                },
                attempts=entry.attempt,
                failed_at=now,
            )
        )
        events.append(
            workspace_id=message.workspace_id,
            type=event_types.MESSAGE_DEAD_LETTERED,
            payload={
                "messageId": str(message.id),
                "attempts": entry.attempt,
                "reason": failure.reason,
            },
            correlation_id=message.correlation_id,
            agent_id=message.to_agent_id,
        )
        self.pending.merge(events.pending)
        logger.warning(
            "message.dead_lettered",
            message_id=str(message.id),
            reason=failure.reason,
            attempts=entry.attempt,
        )
        return DeliveryOutcome(status="dead_letter", message_id=message.id, reason=failure.reason)


def _render_message(message: AgentMessage) -> str:
    """The recipient's prompt text for a delivered message.

    Deliberately plain: the structured payload also reaches the runtime as
    `input_data`, and duplicating it as prose would waste the input budget.
    """
    lines = [f"Message type: {message.message_type}"]
    if message.subject:
        lines.append(f"Subject: {message.subject}")
    body = message.payload_json.get("text") if isinstance(message.payload_json, dict) else None
    if isinstance(body, str) and body.strip():
        lines.append("")
        lines.append(body.strip())
    return "\n".join(lines)


__all__ = ["DELIVERY_NODE_KEY", "DeliveryError", "DeliveryOutcome", "DeliveryService"]
