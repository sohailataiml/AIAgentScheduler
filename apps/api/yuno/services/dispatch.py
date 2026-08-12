"""Post-commit dispatch.

Desired work is written to PostgreSQL first and enqueued afterwards. If the
enqueue fails, the durable row still says `queued`, and the recovery sweep
re-enqueues it - so a Redis outage delays work rather than losing it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from yuno.core.logging import get_logger
from yuno.services.events import PendingNotifications, notify

logger = get_logger(__name__)

EXECUTE_RUN_NODE = "execute_run_node"
DELIVER_MESSAGE = "deliver_message"
FIRE_SCHEDULE_OCCURRENCE = "fire_schedule_occurrence"
SEND_CHANNEL_OUTPUT = "send_channel_output"
SIGNAL_CHANNEL_ACTIVITY = "signal_channel_activity"


@dataclass
class SideEffects:
    """Everything that must happen once, after the transaction commits."""

    run_node_ids: list[uuid.UUID] = field(default_factory=list)
    outbox_ids: list[uuid.UUID] = field(default_factory=list)
    occurrence_ids: list[uuid.UUID] = field(default_factory=list)
    channel_output_ids: list[uuid.UUID] = field(default_factory=list)
    typing_signals: list[tuple[str, str]] = field(default_factory=list)
    """`(channel, chat_id)` hints. Cosmetic, and dropped without complaint."""
    notifications: PendingNotifications = field(default_factory=PendingNotifications)

    def enqueue_node(self, run_node_id: uuid.UUID) -> None:
        self.run_node_ids.append(run_node_id)

    def enqueue_delivery(self, outbox_id: uuid.UUID) -> None:
        self.outbox_ids.append(outbox_id)

    def enqueue_occurrence(self, occurrence_id: uuid.UUID) -> None:
        self.occurrence_ids.append(occurrence_id)

    def enqueue_channel_output(self, output_id: uuid.UUID) -> None:
        self.channel_output_ids.append(output_id)

    def signal_typing(self, channel: str, chat_id: str) -> None:
        self.typing_signals.append((channel, chat_id))

    def merge(self, other: SideEffects) -> None:
        self.run_node_ids.extend(other.run_node_ids)
        self.outbox_ids.extend(other.outbox_ids)
        self.occurrence_ids.extend(other.occurrence_ids)
        self.channel_output_ids.extend(other.channel_output_ids)
        self.typing_signals.extend(other.typing_signals)
        self.notifications.merge(other.notifications)


async def flush(effects: SideEffects) -> None:
    """Run the side effects. Safe to call with nothing pending."""
    await notify(effects.notifications)
    for run_node_id in effects.run_node_ids:
        await enqueue_run_node(run_node_id)
    for outbox_id in effects.outbox_ids:
        await enqueue_message_delivery(outbox_id)
    for occurrence_id in effects.occurrence_ids:
        await enqueue_schedule_occurrence(occurrence_id)
    for output_id in effects.channel_output_ids:
        await enqueue_channel_output(output_id)
    for channel, chat_id in effects.typing_signals:
        await enqueue_typing_signal(channel, chat_id)


async def enqueue_run_node(run_node_id: uuid.UUID) -> bool:
    """Enqueue one node execution.

    The ARQ job id is derived from the node id so an accidental double enqueue
    of the same node collapses into one job. Even if it did not, the node's
    conditional claim makes a duplicate delivery a no-op.
    """
    from yuno.core.redis import get_arq_pool

    try:
        pool = await get_arq_pool()
        await pool.enqueue_job(
            EXECUTE_RUN_NODE, str(run_node_id), _job_id=f"{EXECUTE_RUN_NODE}:{run_node_id}"
        )
    except Exception as exc:  # noqa: BLE001 - recovery sweep owns the retry
        logger.error(
            "dispatch.enqueue_failed",
            run_node_id=str(run_node_id),
            error=type(exc).__name__,
        )
        return False
    return True


async def enqueue_message_delivery(outbox_id: uuid.UUID) -> bool:
    """Enqueue one delivery attempt.

    Deriving the job id from the outbox row collapses an accidental double
    enqueue. Even without that, the conditional claim makes a duplicate a no-op.
    """
    return await _enqueue(DELIVER_MESSAGE, outbox_id, field="outbox_id")


async def enqueue_schedule_occurrence(occurrence_id: uuid.UUID) -> bool:
    """Enqueue one schedule firing."""
    return await _enqueue(FIRE_SCHEDULE_OCCURRENCE, occurrence_id, field="occurrence_id")


async def enqueue_channel_output(output_id: uuid.UUID) -> bool:
    """Enqueue one outbound channel send."""
    return await _enqueue(SEND_CHANNEL_OUTPUT, output_id, field="output_id")


async def enqueue_typing_signal(channel: str, chat_id: str) -> bool:
    """Ask a worker to show the channel's activity indicator.

    A job rather than an inline call because this happens while answering a
    webhook, and Telegram retries a webhook that does not answer quickly. The
    job id collapses repeats within the same second so a chatty conversation
    does not queue a signal per message.
    """
    from yuno.core.redis import get_arq_pool

    try:
        pool = await get_arq_pool()
        await pool.enqueue_job(SIGNAL_CHANNEL_ACTIVITY, channel, chat_id)
    except Exception as exc:  # noqa: BLE001 - a missing typing hint is not a failure
        logger.debug("dispatch.typing_signal_failed", channel=channel, error=type(exc).__name__)
        return False
    return True


async def _enqueue(function: str, entity_id: uuid.UUID, *, field: str) -> bool:
    from yuno.core.redis import get_arq_pool

    try:
        pool = await get_arq_pool()
        await pool.enqueue_job(function, str(entity_id), _job_id=f"{function}:{entity_id}")
    except Exception as exc:  # noqa: BLE001 - the sweep owns the retry
        logger.error(
            "dispatch.enqueue_failed",
            function=function,
            error=type(exc).__name__,
            **{field: str(entity_id)},
        )
        return False
    return True


__all__ = [
    "DELIVER_MESSAGE",
    "EXECUTE_RUN_NODE",
    "FIRE_SCHEDULE_OCCURRENCE",
    "SEND_CHANNEL_OUTPUT",
    "SIGNAL_CHANNEL_ACTIVITY",
    "SideEffects",
    "enqueue_channel_output",
    "enqueue_message_delivery",
    "enqueue_run_node",
    "enqueue_schedule_occurrence",
    "enqueue_typing_signal",
    "flush",
]
