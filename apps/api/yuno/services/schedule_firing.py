"""Turning schedules into runs, exactly once.

Firing is split in two so that neither half has to be clever:

* **Planning** decides which instants a schedule owes and writes one
  `schedule_occurrences` row per instant. The unique constraint on
  `(schedule_id, scheduled_for)` is the exactly-once guarantee - two pollers
  computing the same minute produce one row, not two, and a restarted scheduler
  that replans the same window inserts nothing new.
* **Firing** claims one occurrence with a conditional UPDATE and starts the run
  in the same transaction as the settle. A duplicate job matches zero rows and
  does nothing.

Neither half trusts the clock or the queue. If the scheduler is down for an
hour, planning sees the missed window on the next pass and the schedule's
misfire policy decides what runs; nothing is inferred from how long the process
happened to be asleep.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from yuno.core.ids import new_correlation_id, new_id
from yuno.core.logging import get_logger
from yuno.db.models.agent import AgentSchedule
from yuno.db.models.governance import ScheduleOccurrence
from yuno.db.repositories.schedule import ScheduleRepository
from yuno.domain import event_types
from yuno.domain.enums import MisfirePolicy, OccurrenceStatus, ScheduleKind, TriggerType
from yuno.domain.scheduling import ScheduleSpec, plan
from yuno.services.dispatch import SideEffects
from yuno.services.events import EventService

logger = get_logger("yuno.schedule_firing")


@dataclass
class PlanResult:
    """What one planning pass produced, for logs and tests.

    `due` is the subset of `created` whose instant has arrived. Planning runs
    with a lookahead, so the rest are deliberately left for the sweep to
    enqueue when their minute comes.
    """

    created: list[uuid.UUID] = field(default_factory=list)
    due: list[uuid.UUID] = field(default_factory=list)
    skipped: list[uuid.UUID] = field(default_factory=list)
    schedules_seen: int = 0


def spec_of(schedule: AgentSchedule) -> ScheduleSpec:
    """The scheduling rules of a stored schedule, without its persistence."""
    return ScheduleSpec(
        kind=ScheduleKind(schedule.kind),
        cron=schedule.cron,
        timezone=schedule.timezone,
        interval_seconds=schedule.interval_seconds,
        run_at=schedule.run_at,
        misfire_policy=MisfirePolicy(schedule.misfire_policy),
    )


class SchedulePlanner:
    """Writes the occurrences that schedules owe. Workspace-wide by design."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        lookahead_seconds: int = 0,
        batch_size: int = 100,
    ) -> None:
        self._session = session
        self._schedules = ScheduleRepository(session)
        self._lookahead_seconds = lookahead_seconds
        self._batch_size = batch_size

    async def plan_due(self, *, now: datetime | None = None) -> PlanResult:
        """Plan every schedule whose cursor has reached the horizon."""
        moment = now or datetime.now(UTC)
        horizon = moment + timedelta(seconds=self._lookahead_seconds)
        due = await self._schedules.due_schedules(horizon=horizon, limit=self._batch_size)

        result = PlanResult(schedules_seen=len(due))
        for schedule in due:
            await self._plan_one(schedule, result=result, now=moment)
        return result

    async def _plan_one(
        self, schedule: AgentSchedule, *, result: PlanResult, now: datetime
    ) -> None:
        cursor = schedule.next_fire_at
        try:
            planned = plan(
                spec_of(schedule),
                cursor=cursor,
                now=now,
                lookahead_seconds=self._lookahead_seconds,
            )
        except ValueError as invalid:
            # A schedule whose configuration cannot produce instants is a
            # configuration bug, not a transient failure. Log it and leave the
            # cursor alone so it is still visible as broken.
            logger.error(
                "schedule.unplannable",
                schedule_id=str(schedule.id),
                kind=schedule.kind,
                error=str(invalid),
            )
            return

        fired = 0
        last_fired_at: datetime | None = None
        for occurrence in planned.occurrences:
            status = OccurrenceStatus.PENDING if occurrence.fire else OccurrenceStatus.SKIPPED
            row = await self._schedules.insert_occurrence(
                ScheduleOccurrence(
                    id=new_id(),
                    workspace_id=schedule.workspace_id,
                    schedule_id=schedule.id,
                    scheduled_for=occurrence.scheduled_for,
                    status=status.value,
                    attempt=0,
                    error_message=occurrence.reason or None,
                )
            )
            if row is None:
                # Already planned by another poller or an earlier pass.
                continue
            if occurrence.fire:
                result.created.append(row.id)
                if occurrence.scheduled_for <= now:
                    result.due.append(row.id)
                fired += 1
                last_fired_at = occurrence.scheduled_for
            else:
                result.skipped.append(row.id)

        advanced = await self._schedules.advance_cursor(
            schedule.id,
            expected=cursor,
            next_fire_at=planned.next_fire_at,
            fired_at=last_fired_at,
            fired=fired,
            disable=planned.exhausted,
        )
        if not advanced:
            # Another poller advanced the cursor first. Its occurrences are the
            # same rows ours conflicted with, so there is nothing to repair.
            logger.debug("schedule.cursor_race", schedule_id=str(schedule.id))


class ScheduleFirer:
    """Starts the run for one claimed occurrence."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        lease_owner: uuid.UUID,
        lease_seconds: int,
    ) -> None:
        self._session = session
        self._schedules = ScheduleRepository(session)
        self._lease_owner = lease_owner
        self._lease_seconds = lease_seconds

    async def fire(
        self, occurrence_id: uuid.UUID, *, effects: SideEffects, now: datetime | None = None
    ) -> str:
        """Claim and fire one occurrence. Returns the outcome for logs."""
        moment = now or datetime.now(UTC)
        occurrence = await self._schedules.claim_occurrence(
            occurrence_id,
            lease_owner=self._lease_owner,
            lease_seconds=self._lease_seconds,
            now=moment,
        )
        if occurrence is None:
            return "skipped"

        schedule = await self._session.get(AgentSchedule, occurrence.schedule_id)
        if schedule is None or not schedule.enabled:
            await self._schedules.settle_occurrence(
                occurrence.id,
                lease_owner=self._lease_owner,
                status=OccurrenceStatus.SKIPPED,
                error_message="the schedule is disabled or no longer exists",
                now=moment,
            )
            return "skipped"

        # Deliberately not wrapped in try/except. A failure here must roll the
        # whole transaction back, including the claim, so the occurrence returns
        # to `pending` rather than being marked failed by a session that may
        # already be poisoned. The job records the failure in its own
        # transaction; the lease sweep releases it either way.
        run_id = await self._start_run(schedule, occurrence, effects=effects, now=moment)

        await self._schedules.settle_occurrence(
            occurrence.id,
            lease_owner=self._lease_owner,
            status=OccurrenceStatus.STARTED,
            run_id=run_id,
            now=moment,
        )
        return "started"

    async def record_failure(
        self, occurrence_id: uuid.UUID, *, error: str, now: datetime | None = None
    ) -> None:
        """Mark a rolled-back firing as failed, in a fresh transaction.

        The claim was rolled back with the rest, so this names `pending` as the
        expected status rather than the lease it no longer holds.
        """
        moment = now or datetime.now(UTC)
        occurrence = await self._session.get(ScheduleOccurrence, occurrence_id)
        if occurrence is None or OccurrenceStatus(occurrence.status).is_terminal:
            return
        occurrence.status = OccurrenceStatus.FAILED.value
        occurrence.error_message = error[:2000]
        occurrence.lease_owner = None
        occurrence.lease_expires_at = None
        occurrence.updated_at = moment

    async def _start_run(
        self,
        schedule: AgentSchedule,
        occurrence: ScheduleOccurrence,
        *,
        effects: SideEffects,
        now: datetime,
    ) -> uuid.UUID:
        # Imported here because both services start runs and importing at module
        # scope would make the two modules mutually dependent.
        from yuno.services.agents import AgentService
        from yuno.services.workflows import WorkflowService

        template: dict[str, Any] = dict(schedule.input_template_json or {})
        input_text = str(template.pop("input", "") or "")
        context = {str(key): str(value) for key, value in template.items()}
        context["scheduleId"] = str(schedule.id)
        context["scheduledFor"] = occurrence.scheduled_for.isoformat()
        correlation = new_correlation_id()

        events = EventService(self._session)
        events.append(
            workspace_id=schedule.workspace_id,
            type=event_types.SCHEDULE_FIRED,
            payload={
                "scheduleId": str(schedule.id),
                "occurrenceId": str(occurrence.id),
                "scheduledFor": occurrence.scheduled_for.isoformat(),
                "kind": schedule.kind,
            },
            correlation_id=correlation,
            agent_id=schedule.agent_id,
        )
        effects.notifications.merge(events.pending)

        if schedule.workflow_id is not None:
            workflows = WorkflowService(self._session, workspace_id=schedule.workspace_id)
            started = await workflows.start_run(
                schedule.workflow_id,
                input_text=input_text,
                context=context,
                trigger_type=TriggerType.SCHEDULE,
                trigger_ref=f"schedule:{schedule.id}",
                correlation_id=correlation,
                effects=effects,
            )
            return started.run_id

        if schedule.agent_id is None:  # pragma: no cover - the CHECK forbids it
            raise ValueError("the schedule targets neither an agent nor a workflow")

        agents = AgentService(self._session, workspace_id=schedule.workspace_id)
        turn = await agents.start_test_turn(
            schedule.agent_id,
            input_text=input_text,
            context=context,
            correlation_id=correlation,
            trigger_type=TriggerType.SCHEDULE,
            trigger_ref=f"schedule:{schedule.id}",
            effects=effects,
        )
        return turn.run_id


__all__ = ["PlanResult", "ScheduleFirer", "SchedulePlanner", "spec_of"]
