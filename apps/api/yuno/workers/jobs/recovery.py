"""Recovery sweeps.

These close the two gaps that at-least-once delivery cannot close on its own:

* a worker died mid-turn, leaving a `running` node whose lease expired;
* the durable row said `queued` but the enqueue never reached Redis.

Both are detected from PostgreSQL, which is why losing Redis entirely costs
throughput rather than work.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from yuno.core.logging import get_logger
from yuno.db.repositories.run import RunRepository
from yuno.db.session import unit_of_work
from yuno.services.dispatch import enqueue_run_node
from yuno.workers.context import JobContext

logger = get_logger("yuno.worker.recovery")

STRANDED_AFTER_SECONDS = 90
SWEEP_LIMIT = 100


async def recover_expired_leases(ctx: JobContext) -> int:
    """Return abandoned nodes to the queue and re-enqueue them."""
    del ctx
    async with unit_of_work() as session:
        node_ids = list(await RunRepository(session).reclaim_expired_leases(limit=SWEEP_LIMIT))

    for node_id in node_ids:
        await enqueue_run_node(node_id)
    if node_ids:
        logger.warning("recovery.leases_reclaimed", count=len(node_ids))
    return len(node_ids)


async def recover_unenqueued_work(ctx: JobContext) -> int:
    """Re-enqueue `queued` nodes that no worker ever picked up.

    A node claimed by a live worker is `running`, not `queued`, so this cannot
    steal in-flight work. A duplicate enqueue is harmless anyway: the claim is
    conditional.
    """
    del ctx
    cutoff = datetime.now(UTC) - timedelta(seconds=STRANDED_AFTER_SECONDS)
    async with unit_of_work() as session:
        node_ids = list(
            await RunRepository(session).find_unstarted_queued_nodes(
                older_than=cutoff, limit=SWEEP_LIMIT
            )
        )

    for node_id in node_ids:
        await enqueue_run_node(node_id)
    if node_ids:
        logger.warning("recovery.unenqueued_work_found", count=len(node_ids))
    return len(node_ids)


async def enforce_run_deadlines(ctx: JobContext) -> int:
    """Time out runs that passed `maxRunSeconds`.

    A node already refuses to start past the deadline, but a run whose branches
    are all waiting would otherwise sit unfinished forever. Marking the run and
    cancelling its outstanding nodes is what makes `maxRunSeconds` a real bound
    rather than a hint.
    """
    del ctx
    from yuno.db.repositories.run import RunRepository
    from yuno.db.repositories.workflow import RunGraphRepository
    from yuno.domain import event_types
    from yuno.domain.enums import RunStatus
    from yuno.services.events import EventService, notify

    timed_out = 0
    async with unit_of_work() as session:
        graph = RunGraphRepository(session)
        runs = RunRepository(session)
        events = EventService(session)

        for run_id in await graph.find_overdue_runs(limit=SWEEP_LIMIT):
            run = await runs.get_run_unscoped(run_id)
            if run is None:  # pragma: no cover - selected moments ago
                continue

            await runs.cancel_pending_nodes(run_id)
            moved = await runs.set_run_status(
                run_id,
                expected=[RunStatus.PENDING, RunStatus.RUNNING],
                new_status=RunStatus.TIMED_OUT,
                error_code="run_deadline_exceeded",
                error_message="The run passed its maxRunSeconds deadline.",
            )
            if not moved:
                continue

            timed_out += 1
            events.append(
                workspace_id=run.workspace_id,
                type=event_types.RUN_TIMED_OUT,
                payload={
                    "runId": str(run_id),
                    "status": RunStatus.TIMED_OUT.value,
                    "errorCode": "run_deadline_exceeded",
                },
                correlation_id=run.correlation_id,
                run_id=run_id,
            )
        pending = events.pending

    await notify(pending)
    if timed_out:
        logger.warning("recovery.runs_timed_out", count=timed_out)
    return timed_out


async def requeue_due_retries(ctx: JobContext) -> int:
    """Move nodes whose backoff has elapsed back onto the queue."""
    del ctx
    async with unit_of_work() as session:
        runs = RunRepository(session)
        node_ids = list(await runs.find_due_retries(limit=SWEEP_LIMIT))
        requeued = [node_id for node_id in node_ids if await runs.mark_queued(node_id)]

    for node_id in requeued:
        await enqueue_run_node(node_id)
    if requeued:
        logger.info("recovery.retries_requeued", count=len(requeued))
    return len(requeued)


__all__ = [
    "STRANDED_AFTER_SECONDS",
    "enforce_run_deadlines",
    "recover_expired_leases",
    "recover_unenqueued_work",
    "requeue_due_retries",
]
