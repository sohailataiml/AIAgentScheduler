"""Agent schedule and occurrence repository.

The unique constraint on `(schedule_id, scheduled_for)` is the exactly-once
guarantee: two pollers racing to plan the same minute both compute the same
instant, and `ON CONFLICT DO NOTHING` means only one row exists afterwards.
Claiming an occurrence is a conditional UPDATE, so only one worker fires it.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.db.models.agent import AgentSchedule
from yuno.db.models.governance import ScheduleOccurrence
from yuno.db.util import rows_affected
from yuno.domain.enums import OccurrenceStatus


class ScheduleRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, schedule: AgentSchedule) -> AgentSchedule:
        self._session.add(schedule)
        return schedule

    async def get(self, workspace_id: uuid.UUID, schedule_id: uuid.UUID) -> AgentSchedule | None:
        result = await self._session.execute(
            select(AgentSchedule).where(
                AgentSchedule.id == schedule_id, AgentSchedule.workspace_id == workspace_id
            )
        )
        return result.scalar_one_or_none()

    async def list_for_agent(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID
    ) -> Sequence[AgentSchedule]:
        result = await self._session.execute(
            select(AgentSchedule)
            .where(AgentSchedule.workspace_id == workspace_id, AgentSchedule.agent_id == agent_id)
            .order_by(AgentSchedule.created_at)
        )
        return result.scalars().all()

    async def list_all(
        self, workspace_id: uuid.UUID, *, enabled_only: bool = False
    ) -> Sequence[AgentSchedule]:
        statement: Select[tuple[AgentSchedule]] = select(AgentSchedule).where(
            AgentSchedule.workspace_id == workspace_id
        )
        if enabled_only:
            statement = statement.where(AgentSchedule.enabled.is_(True))
        result = await self._session.execute(statement.order_by(AgentSchedule.created_at))
        return result.scalars().all()

    async def delete(self, workspace_id: uuid.UUID, schedule_id: uuid.UUID) -> bool:
        result = await self._session.execute(
            delete(AgentSchedule).where(
                AgentSchedule.id == schedule_id, AgentSchedule.workspace_id == workspace_id
            )
        )
        return bool(rows_affected(result))

    # --- planning ---------------------------------------------------------

    async def due_schedules(
        self, *, horizon: datetime, limit: int = 100
    ) -> Sequence[AgentSchedule]:
        """Enabled schedules whose cursor has reached the planning horizon.

        Workspace-wide on purpose: the scheduler is infrastructure, not a
        request, and a schedule carries its own workspace.
        """
        result = await self._session.execute(
            select(AgentSchedule)
            .where(
                AgentSchedule.enabled.is_(True),
                AgentSchedule.next_fire_at.is_not(None),
                AgentSchedule.next_fire_at <= horizon,
            )
            .order_by(AgentSchedule.next_fire_at)
            .limit(limit)
        )
        return result.scalars().all()

    async def advance_cursor(
        self,
        schedule_id: uuid.UUID,
        *,
        expected: datetime | None,
        next_fire_at: datetime | None,
        fired_at: datetime | None = None,
        fired: int = 0,
        disable: bool = False,
    ) -> bool:
        """Move the cursor forward, but only from the value we planned against.

        Naming the expected cursor is what stops two pollers from both advancing
        it: the loser matches zero rows and re-reads instead of skipping ahead.
        """
        values: dict[str, Any] = {
            "next_fire_at": next_fire_at,
            "updated_at": datetime.now(UTC),
        }
        if fired:
            values["fire_count"] = AgentSchedule.fire_count + fired
        if fired_at is not None:
            values["last_fire_at"] = fired_at
        if disable:
            # A one-shot that has produced its occurrence has nothing left to do.
            values["enabled"] = False

        result = await self._session.execute(
            update(AgentSchedule)
            .where(
                AgentSchedule.id == schedule_id,
                AgentSchedule.next_fire_at == expected,
            )
            .values(**values)
        )
        return bool(rows_affected(result))

    # --- occurrences ------------------------------------------------------

    async def insert_occurrence(self, occurrence: ScheduleOccurrence) -> ScheduleOccurrence | None:
        """Create one occurrence, or return None when it already exists."""
        values = {
            column.name: getattr(occurrence, column.name)
            for column in ScheduleOccurrence.__table__.columns
            if getattr(occurrence, column.name, None) is not None
        }
        result = await self._session.execute(
            pg_insert(ScheduleOccurrence)
            .values(**values)
            .on_conflict_do_nothing(constraint="uq_schedule_occurrences_schedule_id_scheduled_for")
            .returning(ScheduleOccurrence)
        )
        return result.scalar_one_or_none()

    async def claim_occurrence(
        self,
        occurrence_id: uuid.UUID,
        *,
        lease_owner: uuid.UUID,
        lease_seconds: int,
        now: datetime | None = None,
    ) -> ScheduleOccurrence | None:
        """Take ownership of one firing, but never before its instant.

        Planning runs with a lookahead, so a pending occurrence may be for a
        minute that has not arrived yet. Naming `scheduled_for` here is what
        stops an early job from firing it ahead of time.
        """
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            update(ScheduleOccurrence)
            .where(
                ScheduleOccurrence.id == occurrence_id,
                ScheduleOccurrence.status == OccurrenceStatus.PENDING.value,
                ScheduleOccurrence.scheduled_for <= moment,
            )
            .values(
                status=OccurrenceStatus.LEASED.value,
                lease_owner=lease_owner,
                lease_expires_at=moment + timedelta(seconds=lease_seconds),
                attempt=ScheduleOccurrence.attempt + 1,
                updated_at=moment,
            )
            .returning(ScheduleOccurrence)
        )
        return result.scalar_one_or_none()

    async def settle_occurrence(
        self,
        occurrence_id: uuid.UUID,
        *,
        lease_owner: uuid.UUID,
        status: OccurrenceStatus,
        run_id: uuid.UUID | None = None,
        error_message: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        moment = now or datetime.now(UTC)
        values: dict[str, Any] = {
            "status": status.value,
            "lease_owner": None,
            "lease_expires_at": None,
            "error_message": error_message,
            "updated_at": moment,
        }
        if run_id is not None:
            values["run_id"] = run_id
            values["started_at"] = moment

        result = await self._session.execute(
            update(ScheduleOccurrence)
            .where(
                ScheduleOccurrence.id == occurrence_id,
                ScheduleOccurrence.status == OccurrenceStatus.LEASED.value,
                ScheduleOccurrence.lease_owner == lease_owner,
            )
            .values(**values)
        )
        return bool(rows_affected(result))

    async def list_occurrences(
        self,
        workspace_id: uuid.UUID,
        *,
        schedule_id: uuid.UUID | None = None,
        status: OccurrenceStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[ScheduleOccurrence], int]:
        base: Select[tuple[ScheduleOccurrence]] = select(ScheduleOccurrence).where(
            ScheduleOccurrence.workspace_id == workspace_id
        )
        if schedule_id is not None:
            base = base.where(ScheduleOccurrence.schedule_id == schedule_id)
        if status is not None:
            base = base.where(ScheduleOccurrence.status == status.value)

        total = await self._session.scalar(select(func.count()).select_from(base.subquery()))
        page = await self._session.scalars(
            base.order_by(ScheduleOccurrence.scheduled_for.desc()).limit(limit).offset(offset)
        )
        return page.all(), int(total or 0)

    async def pending_occurrence_ids(
        self, *, limit: int = 100, now: datetime | None = None
    ) -> list[uuid.UUID]:
        """Occurrences that are due but not running, for the recovery sweep."""
        moment = now or datetime.now(UTC)
        rows = await self._session.scalars(
            select(ScheduleOccurrence.id)
            .where(
                ScheduleOccurrence.status == OccurrenceStatus.PENDING.value,
                ScheduleOccurrence.scheduled_for <= moment,
            )
            .order_by(ScheduleOccurrence.scheduled_for)
            .limit(limit)
        )
        return list(rows)

    async def release_expired_occurrence_leases(
        self, *, limit: int = 100, now: datetime | None = None
    ) -> list[uuid.UUID]:
        """Return abandoned occurrences to `pending` so they can fire."""
        moment = now or datetime.now(UTC)
        stale = (
            select(ScheduleOccurrence.id)
            .where(
                ScheduleOccurrence.status == OccurrenceStatus.LEASED.value,
                ScheduleOccurrence.lease_expires_at.is_not(None),
                ScheduleOccurrence.lease_expires_at <= moment,
            )
            .order_by(ScheduleOccurrence.lease_expires_at)
            .limit(limit)
            .scalar_subquery()
        )
        result = await self._session.execute(
            update(ScheduleOccurrence)
            .where(ScheduleOccurrence.id.in_(stale))
            .values(
                status=OccurrenceStatus.PENDING.value,
                lease_owner=None,
                lease_expires_at=None,
                updated_at=moment,
            )
            .returning(ScheduleOccurrence.id)
        )
        return list(result.scalars())


__all__ = ["ScheduleRepository"]
