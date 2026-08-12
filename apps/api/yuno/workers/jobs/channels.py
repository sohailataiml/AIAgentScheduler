"""Outbound channel delivery jobs.

`send_channel_output` is one attempt for one outbound message, and it is the
only job in the platform that opens two transactions around a network call. The
comment in `yuno.services.channel_delivery` explains why; the shape here is the
consequence.

The two cron jobs are the safety net. Between them, an outbound message reaches
its chat whether the enqueue was lost, Redis was down, or the worker holding it
was killed - it is delayed, never dropped.
"""

from __future__ import annotations

import uuid

from yuno.channels.base import ChannelError
from yuno.channels.registry import get_channel_adapter
from yuno.core.ids import new_id
from yuno.core.logging import get_logger
from yuno.db.repositories.channel import ChannelRepository
from yuno.db.session import unit_of_work
from yuno.services.channel_delivery import ChannelSettlement, claim, send
from yuno.services.dispatch import enqueue_channel_output
from yuno.services.events import notify
from yuno.workers.context import JobContext, settings_from

logger = get_logger("yuno.worker.channels")


async def send_channel_output(ctx: JobContext, output_id: str) -> str:
    """Deliver one outbound channel message. Returns the outcome."""
    settings = settings_from(ctx)
    entry_id = uuid.UUID(output_id)
    lease_owner = new_id()

    async with unit_of_work() as session:
        claimed = await claim(
            session,
            entry_id,
            lease_owner=lease_owner,
            lease_seconds=settings.channel_delivery_lease_seconds,
        )

    if claimed is None:
        # Terminal, leased by a live worker, or still backing off. A redelivered
        # job losing the claim is the normal case, not an error.
        logger.debug("job.send_channel_output.skipped", output_id=output_id)
        return "skipped"

    adapter = get_channel_adapter(settings, claimed.channel)
    failure: ChannelError | None = None
    result = None
    try:
        # Deliberately outside every transaction: a provider outage must not
        # hold a database connection open for its duration.
        result = await send(adapter, claimed)
    except ChannelError as channel_failure:
        failure = channel_failure
    except Exception as unexpected:  # noqa: BLE001 - an adapter bug must not strand a lease
        failure = ChannelError(
            f"{type(unexpected).__name__}: {unexpected}",
            reason="adapter_error",
            retryable=True,
        )

    async with unit_of_work() as session:
        settlement = ChannelSettlement(session, lease_owner=lease_owner)
        outcome = (
            await settlement.failed(claimed, failure)
            if failure is not None
            else await settlement.succeeded(claimed, result)
        )
        pending = settlement.pending

    await notify(pending)
    logger.info(
        "job.send_channel_output",
        output_id=output_id,
        channel=claimed.channel,
        outcome=outcome.status,
        attempt=claimed.attempt,
        reason=outcome.reason,
    )
    return outcome.status


async def signal_channel_activity(ctx: JobContext, channel: str, chat_id: str) -> bool:
    """Show the channel's "working on it" indicator.

    A job rather than an inline call because it happens while answering a
    webhook, and a webhook that dawdles gets retried. Purely cosmetic, so it
    never raises and never fails a run.
    """
    settings = settings_from(ctx)
    try:
        await get_channel_adapter(settings, channel).signal_activity(chat_id)
    except Exception as failure:  # noqa: BLE001 - cosmetic by definition
        logger.debug("job.signal_activity_failed", channel=channel, error=type(failure).__name__)
        return False
    return True


async def sweep_due_channel_outputs(ctx: JobContext) -> int:
    """Re-enqueue outputs whose backoff has elapsed or whose enqueue was lost.

    Safe to run aggressively: the claim is conditional, so a duplicate enqueue
    collapses into one send.
    """
    settings = settings_from(ctx)
    async with unit_of_work() as session:
        due = await ChannelRepository(session).due_output_ids(
            limit=settings.channel_delivery_batch_size
        )

    for output_id in due:
        await enqueue_channel_output(output_id)
    if due:
        logger.info("channel.sweep_enqueued", count=len(due))
    return len(due)


async def recover_channel_output_leases(ctx: JobContext) -> int:
    """Return abandoned sends to `pending` and re-enqueue them.

    The consumed attempt is not refunded. A message whose send reliably kills
    its worker therefore still reaches the dead-letter state, where an operator
    can see it, rather than cycling silently forever.
    """
    settings = settings_from(ctx)
    async with unit_of_work() as session:
        reclaimed = await ChannelRepository(session).release_expired_output_leases(
            limit=settings.channel_delivery_batch_size
        )

    for output_id in reclaimed:
        await enqueue_channel_output(output_id)
    if reclaimed:
        logger.warning("channel.leases_reclaimed", count=len(reclaimed))
    return len(reclaimed)


__all__ = [
    "recover_channel_output_leases",
    "send_channel_output",
    "signal_channel_activity",
    "sweep_due_channel_outputs",
]
