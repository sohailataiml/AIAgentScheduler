"""Delivering an outbound message to an external channel.

This is the one delivery path in the platform that makes a *network* call, and
that changes the transaction shape. Agent-to-agent delivery can claim, act, and
settle in a single transaction because its effect is a database insert. Sending
to Telegram cannot: holding a transaction open across a socket would pin a
connection for the length of someone else's outage.

So the attempt is three phases, and the seam between them is deliberate:

    txn: claim (conditional UPDATE, take a lease, count the attempt)
    ---- no transaction ----
    network: send
    txn: settle (sent | retry_wait | dead_letter) + event

A crash in the middle leaves a leased row nobody will settle. The lease expires,
the recovery sweep returns it to `pending`, and the attempt it consumed is *not*
refunded - so a message that reliably kills its worker still reaches the
dead-letter state instead of looping forever.

The failure classification comes from the adapter, not from here. `retryable`
means "trying again could plausibly produce a different answer": a rate limit or
a 5xx, yes; a blocked bot or a malformed request, no. When the provider says how
long to wait, that instruction wins over the platform's own backoff curve -
ignoring `retry_after` is how a rate limit becomes a ban.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from yuno.channels.base import ChannelAdapter, ChannelError, OutboundMessage
from yuno.core.logging import get_logger
from yuno.db.repositories.channel import ChannelRepository
from yuno.domain import event_types
from yuno.domain.backoff import next_attempt_at
from yuno.domain.enums import ChannelOutputStatus
from yuno.services.events import EventService, PendingNotifications

logger = get_logger("yuno.channel.delivery")

MAX_RETRY_AFTER_SECONDS = 900.0
"""Cap on an obeyed `retry_after`. A provider asking for an hour is either
confused or throttling this bot out of usefulness; either way the operator
should see a dead letter rather than a job that silently sleeps."""


@dataclass(frozen=True, slots=True)
class ClaimedOutput:
    """The snapshot a send needs, read once so the transaction can close."""

    output_id: uuid.UUID
    workspace_id: uuid.UUID
    channel: str
    destination: str
    body: str
    reply_to_external_id: str
    attempt: int
    max_attempts: int
    run_id: uuid.UUID | None
    correlation_id: str = ""


@dataclass(frozen=True, slots=True)
class DeliveryOutcome:
    """What one attempt did."""

    status: str
    """`sent`, `retry`, `dead_letter`, or `skipped`."""
    output_id: uuid.UUID | None = None
    reason: str = ""
    external_message_id: str = ""
    segments: int = 0
    simulated: bool = False


async def claim(
    session: AsyncSession,
    output_id: uuid.UUID,
    *,
    lease_owner: uuid.UUID,
    lease_seconds: int,
    now: datetime | None = None,
) -> ClaimedOutput | None:
    """Phase one. Take the lease and read everything the send will need.

    Returning a plain snapshot rather than the ORM row is not fussiness: the
    session closes before the network call, and an attached instance would
    expire the moment it did.
    """
    moment = now or datetime.now(UTC)
    entry = await ChannelRepository(session).claim_output(
        output_id, lease_owner=lease_owner, lease_seconds=lease_seconds, now=moment
    )
    if entry is None:
        return None

    correlation = ""
    if entry.run_id is not None:
        from yuno.db.models.run import WorkflowRun

        run = await session.get(WorkflowRun, entry.run_id)
        if run is not None:
            correlation = run.correlation_id

    return ClaimedOutput(
        output_id=entry.id,
        workspace_id=entry.workspace_id,
        channel=entry.channel,
        destination=entry.destination,
        body=entry.body,
        reply_to_external_id=entry.reply_to_external_id,
        attempt=entry.attempt,
        max_attempts=entry.max_attempts,
        run_id=entry.run_id,
        correlation_id=correlation,
    )


async def send(adapter: ChannelAdapter, claimed: ClaimedOutput) -> Any:
    """Phase two. The network call, outside any transaction.

    A destination that was never resolved is caught here rather than at the
    provider, because "chat not found" is a much worse error message than
    "this node produced no destination".
    """
    if not claimed.destination:
        raise ChannelError(
            "This output has no destination. The workflow's channel node could not "
            "resolve a chat - a run started from the console has no chat to reply to.",
            reason="no_destination",
            retryable=False,
        )
    return await adapter.send(
        OutboundMessage(
            chat_id=claimed.destination,
            text=claimed.body,
            reply_to_external_id=claimed.reply_to_external_id,
        )
    )


class ChannelSettlement:
    """Phase three. Records the result of one attempt in its own transaction."""

    def __init__(self, session: AsyncSession, *, lease_owner: uuid.UUID) -> None:
        self._session = session
        self._lease_owner = lease_owner
        self._channels = ChannelRepository(session)
        self._events = EventService(session)
        self.pending = PendingNotifications()

    async def succeeded(
        self, claimed: ClaimedOutput, result: Any, *, now: datetime | None = None
    ) -> DeliveryOutcome:
        moment = now or datetime.now(UTC)
        settled = await self._channels.settle_output(
            claimed.output_id,
            lease_owner=self._lease_owner,
            status=ChannelOutputStatus.SENT,
            external_message_id=str(getattr(result, "external_message_id", ""))[:64],
            segments=int(getattr(result, "segments", 1)),
            simulated=bool(getattr(result, "simulated", False)),
            now=moment,
        )
        if not settled:
            # The lease expired while the provider was answering, so another
            # worker owns this row now. The message was delivered; saying so
            # would overwrite whatever that worker is in the middle of doing.
            logger.warning("channel.lease_lost_after_send", output_id=str(claimed.output_id))
            return DeliveryOutcome(
                status="skipped", output_id=claimed.output_id, reason="lease_lost"
            )

        connection = await self._channels.get_connection(claimed.workspace_id, claimed.channel)
        if connection is not None:
            await self._channels.touch_outbound(connection.id, now=moment)

        self._events.append(
            workspace_id=claimed.workspace_id,
            type=event_types.CHANNEL_OUTPUT_SENT,
            payload={
                "channel": claimed.channel,
                "outputId": str(claimed.output_id),
                "destination": claimed.destination,
                "attempt": claimed.attempt,
                "segments": int(getattr(result, "segments", 1)),
                "simulated": bool(getattr(result, "simulated", False)),
            },
            correlation_id=claimed.correlation_id,
            run_id=claimed.run_id,
        )
        self.pending.merge(self._events.pending)
        return DeliveryOutcome(
            status="sent",
            output_id=claimed.output_id,
            external_message_id=str(getattr(result, "external_message_id", "")),
            segments=int(getattr(result, "segments", 1)),
            simulated=bool(getattr(result, "simulated", False)),
        )

    async def failed(
        self, claimed: ClaimedOutput, failure: ChannelError, *, now: datetime | None = None
    ) -> DeliveryOutcome:
        moment = now or datetime.now(UTC)
        exhausted = not failure.retryable or claimed.attempt >= claimed.max_attempts

        if not exhausted:
            available_at = self._retry_at(claimed, failure, now=moment)
            await self._channels.settle_output(
                claimed.output_id,
                lease_owner=self._lease_owner,
                status=ChannelOutputStatus.RETRY_WAIT,
                available_at=available_at,
                error=failure.message[:500],
                now=moment,
            )
            self._events.append(
                workspace_id=claimed.workspace_id,
                type=event_types.CHANNEL_OUTPUT_FAILED,
                payload={
                    "channel": claimed.channel,
                    "outputId": str(claimed.output_id),
                    "attempt": claimed.attempt,
                    "maxAttempts": claimed.max_attempts,
                    "reason": failure.reason,
                    "retryAt": available_at.isoformat(),
                },
                correlation_id=claimed.correlation_id,
                run_id=claimed.run_id,
            )
            self.pending.merge(self._events.pending)
            return DeliveryOutcome(
                status="retry", output_id=claimed.output_id, reason=failure.reason
            )

        await self._channels.settle_output(
            claimed.output_id,
            lease_owner=self._lease_owner,
            status=ChannelOutputStatus.DEAD_LETTER,
            error=failure.message[:500],
            now=moment,
        )
        self._events.append(
            workspace_id=claimed.workspace_id,
            type=event_types.CHANNEL_OUTPUT_DEAD_LETTERED,
            payload={
                "channel": claimed.channel,
                "outputId": str(claimed.output_id),
                "attempts": claimed.attempt,
                "reason": failure.reason,
                "retryable": failure.retryable,
            },
            correlation_id=claimed.correlation_id,
            run_id=claimed.run_id,
        )
        self.pending.merge(self._events.pending)
        logger.warning(
            "channel.output_dead_lettered",
            output_id=str(claimed.output_id),
            channel=claimed.channel,
            reason=failure.reason,
            attempts=claimed.attempt,
        )
        return DeliveryOutcome(
            status="dead_letter", output_id=claimed.output_id, reason=failure.reason
        )

    def _retry_at(
        self, claimed: ClaimedOutput, failure: ChannelError, *, now: datetime
    ) -> datetime:
        """When to try again.

        The provider's own instruction wins when it gave one: exponential
        backoff that undercuts a stated `retry_after` just earns another rate
        limit. It is capped so an implausible value cannot park a reply for an
        hour instead of surfacing it as a dead letter.
        """
        hint = failure.retry_after_seconds
        if hint is not None and hint > 0:
            return now + timedelta(seconds=min(float(hint), MAX_RETRY_AFTER_SECONDS))
        return next_attempt_at(claimed.attempt, now=now)


__all__ = [
    "MAX_RETRY_AFTER_SECONDS",
    "ChannelSettlement",
    "ClaimedOutput",
    "DeliveryOutcome",
    "claim",
    "send",
]
