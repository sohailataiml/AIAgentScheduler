"""Schedule planning and firing jobs.

`plan_schedules` runs on the scheduler process only, so scaling workers never
multiplies firings. Even if it did, planning is idempotent: the unique
constraint on `(schedule_id, scheduled_for)` means a second planner writes
nothing.

`fire_schedule_occurrence` runs on the work queue like any other job, because
starting a run can be slow and the scheduler must stay free to keep time.
"""

from __future__ import annotations

import uuid

from yuno.core.ids import new_id
from yuno.core.logging import get_logger
from yuno.db.repositories.schedule import ScheduleRepository
from yuno.db.session import unit_of_work
from yuno.services.dispatch import SideEffects, enqueue_schedule_occurrence, flush
from yuno.services.schedule_firing import ScheduleFirer, SchedulePlanner
from yuno.workers.context import JobContext, settings_from

logger = get_logger("yuno.worker.scheduling")


async def plan_schedules(ctx: JobContext) -> int:
    """Write the occurrences every due schedule owes, then enqueue them."""
    settings = settings_from(ctx)
    async with unit_of_work() as session:
        planner = SchedulePlanner(
            session,
            lookahead_seconds=settings.schedule_lookahead_seconds,
            batch_size=settings.schedule_batch_size,
        )
        result = await planner.plan_due()

    # Only what is already due. A lookahead occurrence is enqueued by the sweep
    # once its instant arrives, so nothing fires early.
    for occurrence_id in result.due:
        await enqueue_schedule_occurrence(occurrence_id)

    if result.created or result.skipped:
        logger.info(
            "schedule.planned",
            created=len(result.created),
            due=len(result.due),
            skipped=len(result.skipped),
            schedules=result.schedules_seen,
        )
    return len(result.created)


async def fire_schedule_occurrence(ctx: JobContext, occurrence_id: str) -> str:
    """Fire one occurrence. Returns the outcome for logs and tests."""
    settings = settings_from(ctx)
    entity_id = uuid.UUID(occurrence_id)
    lease_owner = new_id()

    effects = SideEffects()
    try:
        async with unit_of_work() as session:
            firer = ScheduleFirer(
                session,
                lease_owner=lease_owner,
                lease_seconds=settings.schedule_lease_seconds,
            )
            outcome = await firer.fire(entity_id, effects=effects)
    except Exception as failure:  # noqa: BLE001 - recorded, then re-raised to ARQ
        # The firing transaction rolled back, claim included. Record why in a
        # fresh transaction so the occurrence is not silently retried forever.
        async with unit_of_work() as session:
            await ScheduleFirer(
                session, lease_owner=lease_owner, lease_seconds=settings.schedule_lease_seconds
            ).record_failure(entity_id, error=f"{type(failure).__name__}: {failure}")
        logger.error(
            "schedule.fire_failed",
            occurrence_id=occurrence_id,
            error=type(failure).__name__,
        )
        return "failed"

    await flush(effects)
    logger.info("job.fire_schedule_occurrence", occurrence_id=occurrence_id, outcome=outcome)
    return outcome


async def sweep_due_occurrences(ctx: JobContext) -> int:
    """Re-enqueue occurrences that are due but were never picked up.

    A duplicate enqueue is harmless: the claim is conditional.
    """
    settings = settings_from(ctx)
    async with unit_of_work() as session:
        due = await ScheduleRepository(session).pending_occurrence_ids(
            limit=settings.schedule_batch_size
        )

    for occurrence_id in due:
        await enqueue_schedule_occurrence(occurrence_id)
    if due:
        logger.info("schedule.sweep_enqueued", count=len(due))
    return len(due)


async def recover_occurrence_leases(ctx: JobContext) -> int:
    """Return abandoned occurrences to `pending` and re-enqueue them."""
    settings = settings_from(ctx)
    async with unit_of_work() as session:
        reclaimed = await ScheduleRepository(session).release_expired_occurrence_leases(
            limit=settings.schedule_batch_size
        )

    for occurrence_id in reclaimed:
        await enqueue_schedule_occurrence(occurrence_id)
    if reclaimed:
        logger.warning("schedule.leases_reclaimed", count=len(reclaimed))
    return len(reclaimed)


__all__ = [
    "fire_schedule_occurrence",
    "plan_schedules",
    "recover_occurrence_leases",
    "sweep_due_occurrences",
]
