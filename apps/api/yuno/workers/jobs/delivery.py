"""Message delivery jobs.

`deliver_message` is one attempt for one outbox entry. `sweep_due_deliveries`
is the safety net: it finds entries whose backoff has elapsed or whose enqueue
never reached Redis, so a Redis outage delays delivery instead of losing it.
"""

from __future__ import annotations

import uuid

from yuno.core.ids import new_id
from yuno.core.logging import get_logger
from yuno.db.repositories.messaging import MessagingRepository
from yuno.db.session import unit_of_work
from yuno.services.delivery import DeliveryService
from yuno.services.dispatch import enqueue_message_delivery, enqueue_run_node
from yuno.services.events import notify
from yuno.workers.context import JobContext, settings_from

logger = get_logger("yuno.worker.delivery")


async def deliver_message(ctx: JobContext, outbox_id: str) -> str:
    """Deliver one message. Returns the outcome for logs and tests."""
    settings = settings_from(ctx)
    entry_id = uuid.UUID(outbox_id)

    async with unit_of_work() as session:
        service = DeliveryService(
            session,
            lease_owner=new_id(),
            lease_seconds=settings.delivery_lease_seconds,
        )
        outcome = await service.attempt(entry_id)
        pending = service.pending

    await notify(pending)
    if outcome.run_node_id is not None:
        # Enqueued only after commit: a crash here leaves a `queued` node the
        # recovery sweep will pick up.
        await enqueue_run_node(outcome.run_node_id)

    logger.info(
        "job.deliver_message",
        outbox_id=outbox_id,
        outcome=outcome.status,
        reason=outcome.reason,
    )
    return outcome.status


async def sweep_due_deliveries(ctx: JobContext) -> int:
    """Re-enqueue outbox entries that are due but not running.

    A duplicate enqueue is harmless because the claim is conditional, so this
    can be aggressive without risking a double delivery.
    """
    settings = settings_from(ctx)
    async with unit_of_work() as session:
        due = await MessagingRepository(session).due_outbox_ids(limit=settings.delivery_batch_size)

    for outbox_id in due:
        await enqueue_message_delivery(outbox_id)
    if due:
        logger.info("delivery.sweep_enqueued", count=len(due))
    return len(due)


async def recover_delivery_leases(ctx: JobContext) -> int:
    """Return abandoned deliveries to `pending` and re-enqueue them.

    The consumed attempt is not refunded, so a message that keeps killing its
    worker still reaches the dead-letter queue rather than looping forever.
    """
    settings = settings_from(ctx)
    async with unit_of_work() as session:
        reclaimed = await MessagingRepository(session).release_expired_outbox_leases(
            limit=settings.delivery_batch_size
        )

    for outbox_id in reclaimed:
        await enqueue_message_delivery(outbox_id)
    if reclaimed:
        logger.warning("delivery.leases_reclaimed", count=len(reclaimed))
    return len(reclaimed)


__all__ = ["deliver_message", "recover_delivery_leases", "sweep_due_deliveries"]
