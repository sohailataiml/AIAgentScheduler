"""Agent schedule application service.

Configuration is validated here and `next_fire_at` is always recomputed from the
schedule's own rules, so the stored cursor can never drift from the expression
that produced it. Firing is owned by `schedule_firing`; this service owns the
durable configuration those jobs read.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from yuno.api.schemas.schedule import ScheduleCreate, ScheduleUpdate
from yuno.core.errors import NotFoundError, ValidationFailedError
from yuno.core.ids import new_id
from yuno.db.models.agent import AgentSchedule
from yuno.db.models.governance import ScheduleOccurrence
from yuno.db.repositories.schedule import ScheduleRepository
from yuno.domain.enums import MisfirePolicy, OccurrenceStatus, ScheduleKind
from yuno.domain.policies import ScheduleConfig
from yuno.domain.scheduling import ScheduleSpec, advance

MAX_SCHEDULES_PER_AGENT = 10


class ScheduleService:
    def __init__(self, session: AsyncSession, *, workspace_id: uuid.UUID) -> None:
        self._session = session
        self._workspace_id = workspace_id
        self._schedules = ScheduleRepository(session)

    async def list_for_agent(self, agent_id: uuid.UUID) -> Sequence[AgentSchedule]:
        return await self._schedules.list_for_agent(self._workspace_id, agent_id)

    async def list_all(self, *, enabled_only: bool = False) -> Sequence[AgentSchedule]:
        return await self._schedules.list_all(self._workspace_id, enabled_only=enabled_only)

    async def get(self, schedule_id: uuid.UUID) -> AgentSchedule:
        schedule = await self._schedules.get(self._workspace_id, schedule_id)
        if schedule is None:
            raise NotFoundError("Schedule not found.", details={"scheduleId": str(schedule_id)})
        return schedule

    async def create(self, agent_id: uuid.UUID | None, payload: ScheduleCreate) -> AgentSchedule:
        if agent_id is None and payload.workflow_id is None:
            raise ValidationFailedError(
                "A schedule must target either an agent or a workflow.",
            )
        spec = self._spec_from_create(payload)

        schedule = AgentSchedule(
            id=new_id(),
            workspace_id=self._workspace_id,
            agent_id=agent_id,
            workflow_id=payload.workflow_id,
            kind=payload.kind.value,
            cron=payload.cron,
            interval_seconds=payload.interval_seconds,
            run_at=payload.run_at,
            timezone=payload.timezone,
            input_template_json=payload.input_template,
            enabled=payload.enabled,
            misfire_policy=payload.misfire_policy.value,
            next_fire_at=self._compute_next(spec, enabled=payload.enabled),
        )
        self._schedules.add(schedule)
        await self._session.flush()
        return schedule

    async def update(self, schedule_id: uuid.UUID, payload: ScheduleUpdate) -> AgentSchedule:
        schedule = await self.get(schedule_id)

        kind = payload.kind or ScheduleKind(schedule.kind)
        cron = payload.cron if payload.cron is not None else schedule.cron
        timezone = payload.timezone if payload.timezone is not None else schedule.timezone
        interval = (
            payload.interval_seconds
            if payload.interval_seconds is not None
            else schedule.interval_seconds
        )
        run_at = payload.run_at if payload.run_at is not None else schedule.run_at
        enabled = payload.enabled if payload.enabled is not None else schedule.enabled
        misfire = payload.misfire_policy or MisfirePolicy(schedule.misfire_policy)

        # Cron is still validated through `ScheduleConfig` so an invalid
        # expression is refused with the same message it always was.
        if kind is ScheduleKind.CRON:
            ScheduleConfig(cron=cron, timezone=timezone, misfire_policy=misfire)
        spec = ScheduleSpec(
            kind=kind,
            cron=cron,
            timezone=timezone,
            interval_seconds=interval,
            run_at=run_at,
            misfire_policy=misfire,
        )
        self._require_setting(spec)

        schedule.kind = kind.value
        schedule.cron = cron
        schedule.interval_seconds = interval
        schedule.run_at = run_at
        schedule.timezone = timezone
        if payload.input_template is not None:
            schedule.input_template_json = payload.input_template
        if payload.workflow_id is not None:
            schedule.workflow_id = payload.workflow_id
        schedule.enabled = enabled
        schedule.misfire_policy = misfire.value
        schedule.next_fire_at = self._compute_next(spec, enabled=enabled)

        await self._session.flush()
        return schedule

    async def delete(self, schedule_id: uuid.UUID) -> None:
        deleted = await self._schedules.delete(self._workspace_id, schedule_id)
        if not deleted:
            raise NotFoundError("Schedule not found.", details={"scheduleId": str(schedule_id)})

    async def list_occurrences(
        self,
        *,
        schedule_id: uuid.UUID | None = None,
        status: OccurrenceStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[ScheduleOccurrence], int]:
        return await self._schedules.list_occurrences(
            self._workspace_id,
            schedule_id=schedule_id,
            status=status,
            limit=limit,
            offset=offset,
        )

    def _spec_from_create(self, payload: ScheduleCreate) -> ScheduleSpec:
        if payload.kind is ScheduleKind.CRON:
            ScheduleConfig(
                cron=payload.cron,
                timezone=payload.timezone,
                input_template=payload.input_template,
                enabled=payload.enabled,
                misfire_policy=payload.misfire_policy,
            )
        spec = ScheduleSpec(
            kind=payload.kind,
            cron=payload.cron,
            timezone=payload.timezone,
            interval_seconds=payload.interval_seconds,
            run_at=payload.run_at,
            misfire_policy=payload.misfire_policy,
        )
        self._require_setting(spec)
        return spec

    @staticmethod
    def _require_setting(spec: ScheduleSpec) -> None:
        """Reject a schedule the CHECK constraint would reject anyway."""
        problems = {
            ScheduleKind.CRON: (not spec.cron.strip(), "a cron schedule needs a cron expression"),
            ScheduleKind.INTERVAL: (
                spec.interval_seconds is None,
                "an interval schedule needs intervalSeconds",
            ),
            ScheduleKind.ONE_SHOT: (spec.run_at is None, "a one-shot schedule needs runAt"),
        }
        broken, message = problems[spec.kind]
        if broken:
            raise ValidationFailedError(message, details={"kind": spec.kind.value})

    @staticmethod
    def _compute_next(spec: ScheduleSpec, *, enabled: bool) -> datetime | None:
        """A disabled schedule has no cursor, so re-enabling never back-fires."""
        if not enabled:
            return None
        return advance(spec, after=datetime.now(UTC))


__all__ = ["MAX_SCHEDULES_PER_AGENT", "ScheduleService"]
