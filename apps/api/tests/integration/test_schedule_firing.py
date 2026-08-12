"""Scheduling: planning, exactly-once firing, and recovery.

The exactly-once guarantee is a database constraint, not application logic, so
it can only be proven against a real PostgreSQL: two concurrent planners racing
on the same instant, and two workers racing on the same occurrence.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from yuno.core.ids import new_id
from yuno.db.models.agent import AgentSchedule
from yuno.db.models.governance import ScheduleOccurrence
from yuno.db.models.run import WorkflowRun
from yuno.db.repositories.schedule import ScheduleRepository
from yuno.domain.enums import OccurrenceStatus, ScheduleKind, TriggerType
from yuno.services.dispatch import SideEffects
from yuno.services.schedule_firing import ScheduleFirer, SchedulePlanner

pytestmark = pytest.mark.integration


async def create_agent(client: AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/api/v1/agents", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def create_schedule(
    client: AsyncClient, agent_id: str, body: dict[str, Any]
) -> dict[str, Any]:
    response = await client.post(f"/api/v1/agents/{agent_id}/schedules", json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def backdate(session: AsyncSession, schedule_id: uuid.UUID, *, seconds: int) -> None:
    """Move a schedule into the past so it is due now.

    A one-shot's cursor *is* its moment, so both move together - otherwise the
    fixture would describe a state the scheduler can never produce.
    """
    schedule = await session.get(AgentSchedule, schedule_id)
    assert schedule is not None
    moment = datetime.now(UTC) - timedelta(seconds=seconds)
    schedule.next_fire_at = moment
    if schedule.kind == ScheduleKind.ONE_SHOT.value:
        schedule.run_at = moment
    await session.commit()


class TestScheduleConfiguration:
    async def test_a_cron_schedule_still_works_exactly_as_before(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        # The payload that worked before this milestone must still work: `kind`
        # defaults to cron and nothing else is required.
        agent = await create_agent(api_client, agent_payload)

        schedule = await create_schedule(api_client, agent["id"], {"cron": "0 9 * * 1-5"})

        assert schedule["kind"] == ScheduleKind.CRON.value
        assert schedule["cron"] == "0 9 * * 1-5"
        assert schedule["nextFireAt"] is not None

    async def test_an_interval_schedule_is_accepted(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)

        schedule = await create_schedule(
            api_client, agent["id"], {"kind": "interval", "intervalSeconds": 60}
        )

        assert schedule["intervalSeconds"] == 60
        assert schedule["nextFireAt"] is not None

    async def test_a_one_shot_schedule_is_accepted(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        moment = (datetime.now(UTC) + timedelta(hours=1)).isoformat()

        schedule = await create_schedule(
            api_client, agent["id"], {"kind": "one_shot", "runAt": moment}
        )

        assert schedule["kind"] == ScheduleKind.ONE_SHOT.value
        assert schedule["runAt"] is not None

    @pytest.mark.parametrize(
        "body",
        [
            {"kind": "interval"},
            {"kind": "one_shot"},
            {"kind": "cron", "cron": ""},
            {"kind": "interval", "intervalSeconds": 5},
        ],
    )
    async def test_a_kind_without_its_setting_is_refused(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], body: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)

        response = await api_client.post(f"/api/v1/agents/{agent['id']}/schedules", json=body)

        assert response.status_code == 422, response.text

    async def test_a_disabled_schedule_has_no_cursor(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)

        schedule = await create_schedule(
            api_client, agent["id"], {"cron": "* * * * *", "enabled": False}
        )

        assert schedule["nextFireAt"] is None


class TestPlanning:
    async def test_a_due_schedule_produces_one_pending_occurrence(
        self, api_client: AsyncClient, session: AsyncSession, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        schedule = await create_schedule(
            api_client, agent["id"], {"kind": "interval", "intervalSeconds": 60}
        )
        await backdate(session, uuid.UUID(schedule["id"]), seconds=5)

        result = await SchedulePlanner(session).plan_due()
        await session.commit()

        assert len(result.created) == 1
        occurrence = await session.get(ScheduleOccurrence, result.created[0])
        assert occurrence is not None
        assert occurrence.status == OccurrenceStatus.PENDING.value

    async def test_replanning_the_same_window_creates_nothing_new(
        self, api_client: AsyncClient, session: AsyncSession, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        schedule = await create_schedule(
            api_client, agent["id"], {"kind": "interval", "intervalSeconds": 60}
        )
        await backdate(session, uuid.UUID(schedule["id"]), seconds=5)

        first = await SchedulePlanner(session).plan_due()
        await session.commit()
        second = await SchedulePlanner(session).plan_due()
        await session.commit()

        assert len(first.created) == 1
        assert second.created == []

    async def test_concurrent_planners_produce_one_occurrence(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        schedule = await create_schedule(
            api_client, agent["id"], {"kind": "interval", "intervalSeconds": 60}
        )
        await backdate(session, uuid.UUID(schedule["id"]), seconds=5)

        async def run_planner() -> int:
            async with session_factory() as own:
                result = await SchedulePlanner(own).plan_due()
                await own.commit()
                return len(result.created)

        created = await asyncio.gather(run_planner(), run_planner(), run_planner())

        total = await session.scalar(select(func.count()).select_from(ScheduleOccurrence))
        assert total == 1
        # Exactly one planner may claim it; the others insert nothing.
        assert sum(created) == 1

    async def test_a_missed_window_fires_once_and_records_the_rest(
        self, api_client: AsyncClient, session: AsyncSession, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        schedule = await create_schedule(
            api_client,
            agent["id"],
            {"kind": "interval", "intervalSeconds": 60, "misfirePolicy": "fire_once"},
        )
        # Five minutes of downtime: five instants owed, one may run.
        await backdate(session, uuid.UUID(schedule["id"]), seconds=300)

        result = await SchedulePlanner(session).plan_due()
        await session.commit()

        assert len(result.created) == 1
        assert len(result.skipped) >= 4
        skipped = await session.scalar(
            select(func.count())
            .select_from(ScheduleOccurrence)
            .where(ScheduleOccurrence.status == OccurrenceStatus.SKIPPED.value)
        )
        assert skipped == len(result.skipped)

    async def test_skip_policy_runs_none_of_a_missed_window(
        self, api_client: AsyncClient, session: AsyncSession, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        schedule = await create_schedule(
            api_client,
            agent["id"],
            {"kind": "interval", "intervalSeconds": 60, "misfirePolicy": "skip"},
        )
        await backdate(session, uuid.UUID(schedule["id"]), seconds=300)

        result = await SchedulePlanner(session).plan_due()
        await session.commit()

        assert result.created == []
        assert len(result.skipped) >= 5

    async def test_a_one_shot_is_disabled_once_it_has_fired(
        self, api_client: AsyncClient, session: AsyncSession, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        moment = datetime.now(UTC) + timedelta(seconds=1)
        schedule = await create_schedule(
            api_client, agent["id"], {"kind": "one_shot", "runAt": moment.isoformat()}
        )
        await backdate(session, uuid.UUID(schedule["id"]), seconds=1)

        await SchedulePlanner(session).plan_due()
        await session.commit()

        row = await session.get(AgentSchedule, uuid.UUID(schedule["id"]))
        assert row is not None
        assert row.enabled is False
        assert row.next_fire_at is None


class TestFiring:
    async def test_firing_starts_a_run_for_the_agent(
        self, api_client: AsyncClient, session: AsyncSession, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        schedule = await create_schedule(
            api_client,
            agent["id"],
            {
                "kind": "interval",
                "intervalSeconds": 60,
                "inputTemplate": {"input": "the scheduled brief"},
            },
        )
        await backdate(session, uuid.UUID(schedule["id"]), seconds=5)
        planned = await SchedulePlanner(session).plan_due()
        await session.commit()

        effects = SideEffects()
        outcome = await ScheduleFirer(session, lease_owner=new_id(), lease_seconds=30).fire(
            planned.created[0], effects=effects
        )
        await session.commit()

        assert outcome == "started"
        occurrence = await session.get(ScheduleOccurrence, planned.created[0])
        assert occurrence is not None
        assert occurrence.status == OccurrenceStatus.STARTED.value
        assert occurrence.run_id is not None
        run = await session.get(WorkflowRun, occurrence.run_id)
        assert run is not None
        assert run.trigger_type == TriggerType.SCHEDULE.value
        assert run.input_json["input"] == "the scheduled brief"

    async def test_a_second_firing_of_the_same_occurrence_does_nothing(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        schedule = await create_schedule(
            api_client, agent["id"], {"kind": "interval", "intervalSeconds": 60}
        )
        await backdate(session, uuid.UUID(schedule["id"]), seconds=5)
        planned = await SchedulePlanner(session).plan_due()
        await session.commit()

        async def fire() -> str:
            async with session_factory() as own:
                outcome = await ScheduleFirer(own, lease_owner=new_id(), lease_seconds=30).fire(
                    planned.created[0], effects=SideEffects()
                )
                await own.commit()
                return outcome

        assert await fire() == "started"
        assert await fire() == "skipped"

        runs = await session.scalar(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.trigger_type == TriggerType.SCHEDULE.value)
        )
        assert runs == 1

    async def test_concurrent_firings_produce_one_run(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        schedule = await create_schedule(
            api_client, agent["id"], {"kind": "interval", "intervalSeconds": 60}
        )
        await backdate(session, uuid.UUID(schedule["id"]), seconds=5)
        planned = await SchedulePlanner(session).plan_due()
        await session.commit()

        async def fire() -> str:
            async with session_factory() as own:
                outcome = await ScheduleFirer(own, lease_owner=new_id(), lease_seconds=30).fire(
                    planned.created[0], effects=SideEffects()
                )
                await own.commit()
                return outcome

        results = await asyncio.gather(fire(), fire(), fire())

        assert results.count("started") == 1
        runs = await session.scalar(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.trigger_type == TriggerType.SCHEDULE.value)
        )
        assert runs == 1

    async def test_a_disabled_schedule_does_not_fire_its_pending_occurrence(
        self, api_client: AsyncClient, session: AsyncSession, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        schedule = await create_schedule(
            api_client, agent["id"], {"kind": "interval", "intervalSeconds": 60}
        )
        await backdate(session, uuid.UUID(schedule["id"]), seconds=5)
        planned = await SchedulePlanner(session).plan_due()
        await session.commit()

        disabled = await api_client.patch(
            f"/api/v1/schedules/{schedule['id']}", json={"enabled": False}
        )
        assert disabled.status_code == 200, disabled.text

        outcome = await ScheduleFirer(session, lease_owner=new_id(), lease_seconds=30).fire(
            planned.created[0], effects=SideEffects()
        )
        await session.commit()

        assert outcome == "skipped"
        occurrence = await session.get(ScheduleOccurrence, planned.created[0])
        assert occurrence is not None
        assert occurrence.status == OccurrenceStatus.SKIPPED.value

    async def test_an_expired_firing_lease_returns_the_occurrence_to_pending(
        self, api_client: AsyncClient, session: AsyncSession, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        schedule = await create_schedule(
            api_client, agent["id"], {"kind": "interval", "intervalSeconds": 60}
        )
        await backdate(session, uuid.UUID(schedule["id"]), seconds=5)
        planned = await SchedulePlanner(session).plan_due()
        await session.commit()

        repository = ScheduleRepository(session)
        claimed = await repository.claim_occurrence(
            planned.created[0], lease_owner=new_id(), lease_seconds=-1
        )
        assert claimed is not None
        await session.commit()

        reclaimed = await repository.release_expired_occurrence_leases()
        await session.commit()

        assert planned.created[0] in reclaimed
        occurrence = await session.get(ScheduleOccurrence, planned.created[0])
        assert occurrence is not None
        assert occurrence.status == OccurrenceStatus.PENDING.value


class TestOccurrenceApi:
    async def test_occurrences_are_listable(
        self, api_client: AsyncClient, session: AsyncSession, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        schedule = await create_schedule(
            api_client, agent["id"], {"kind": "interval", "intervalSeconds": 60}
        )
        await backdate(session, uuid.UUID(schedule["id"]), seconds=5)
        await SchedulePlanner(session).plan_due()
        await session.commit()

        listed = await api_client.get(f"/api/v1/schedule-occurrences?scheduleId={schedule['id']}")

        assert listed.status_code == 200
        assert listed.json()["total"] == 1

    async def test_schedules_are_listable_workspace_wide(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        await create_schedule(api_client, agent["id"], {"cron": "0 9 * * *"})
        await create_schedule(api_client, agent["id"], {"kind": "interval", "intervalSeconds": 300})

        listed = await api_client.get("/api/v1/schedules")

        assert listed.status_code == 200
        assert len(listed.json()) == 2
