"""The M3 worker jobs, exercised as the worker actually calls them.

The services underneath are covered elsewhere; what these tests add is the job
boundary itself - claiming and settling in the right transactions, enqueueing
only after commit, and returning a truthful outcome. A sweep that silently
enqueued nothing would pass every service test and still leave work stranded.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.core.config import Settings
from yuno.core.ids import new_id
from yuno.db.models.agent import AgentSchedule
from yuno.db.models.governance import ConversationSummary, ScheduleOccurrence
from yuno.db.models.memory import Memory
from yuno.db.models.messaging import AgentMessage, OutboxMessage
from yuno.db.models.run import WorkflowRun
from yuno.db.repositories.messaging import MessagingRepository
from yuno.db.repositories.schedule import ScheduleRepository
from yuno.domain.enums import MemoryKind, OccurrenceStatus, OutboxStatus, TriggerType
from yuno.runtimes.fake import FakeRuntimeAdapter
from yuno.services.execution import ExecutionService
from yuno.workers.jobs.delivery import (
    deliver_message,
    recover_delivery_leases,
    sweep_due_deliveries,
)
from yuno.workers.jobs.memory import summarise_conversations
from yuno.workers.jobs.scheduling import (
    fire_schedule_occurrence,
    plan_schedules,
    recover_occurrence_leases,
    sweep_due_occurrences,
)

pytestmark = pytest.mark.integration

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-0000000000ff")


def job_context(settings: Settings) -> dict[Any, Any]:
    """What ARQ threads through a job: the settings its startup resolved."""
    return {"settings": settings}


async def create_agent(client: AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/api/v1/agents", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def run_node(settings: Settings, node_id: str) -> str:
    return await ExecutionService(settings, FakeRuntimeAdapter()).execute(uuid.UUID(node_id))


async def a_pending_message(
    client: AsyncClient, settings: Settings, session: AsyncSession, payload: dict[str, Any]
) -> tuple[AgentMessage, OutboxMessage]:
    """A real message produced by a real turn, waiting to be delivered."""
    sender = await create_agent(client, payload)
    await create_agent(client, {**payload, "slug": "editor", "name": "Editor"})
    turn = await client.post(
        f"/api/v1/agents/{sender['id']}/test-turn",
        json={"input": "Draft the brief", "context": {"replyTo": "editor"}},
    )
    assert turn.status_code == 202, turn.text
    await run_node(settings, turn.json()["runNodeId"])

    message = (await session.scalars(select(AgentMessage))).one()
    entry = await MessagingRepository(session).get_outbox_for_message(message.id)
    assert entry is not None
    return message, entry


async def a_due_schedule(
    client: AsyncClient, session: AsyncSession, payload: dict[str, Any]
) -> AgentSchedule:
    agent = await create_agent(client, payload)
    created = await client.post(
        f"/api/v1/agents/{agent['id']}/schedules",
        json={"kind": "interval", "intervalSeconds": 60},
    )
    assert created.status_code == 201, created.text
    schedule = await session.get(AgentSchedule, uuid.UUID(created.json()["id"]))
    assert schedule is not None
    schedule.next_fire_at = datetime.now(UTC) - timedelta(seconds=5)
    await session.commit()
    return schedule


async def due_occurrence(session: AsyncSession) -> ScheduleOccurrence:
    """The one occurrence whose instant has arrived."""
    rows = await session.scalars(
        select(ScheduleOccurrence)
        .where(ScheduleOccurrence.scheduled_for <= datetime.now(UTC))
        .order_by(ScheduleOccurrence.scheduled_for)
    )
    occurrences = list(rows)
    assert len(occurrences) == 1, f"expected one due occurrence, found {len(occurrences)}"
    return occurrences[0]


class TestDeliveryJobs:
    async def test_delivering_a_message_starts_the_recipients_run(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        _, entry = await a_pending_message(api_client, integration_settings, session, agent_payload)

        outcome = await deliver_message(job_context(integration_settings), str(entry.id))

        assert outcome == "delivered"
        runs = await session.scalar(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.trigger_type == TriggerType.MESSAGE.value)
        )
        assert runs == 1

    async def test_a_redelivered_job_is_a_no_op(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        _, entry = await a_pending_message(api_client, integration_settings, session, agent_payload)
        context = job_context(integration_settings)

        assert await deliver_message(context, str(entry.id)) == "delivered"
        assert await deliver_message(context, str(entry.id)) == "skipped"

        runs = await session.scalar(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.trigger_type == TriggerType.MESSAGE.value)
        )
        assert runs == 1

    async def test_the_sweep_finds_an_entry_whose_enqueue_never_landed(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        # Exactly the state a Redis outage leaves: the row says pending and
        # nothing is on the queue.
        await a_pending_message(api_client, integration_settings, session, agent_payload)

        found = await sweep_due_deliveries(job_context(integration_settings))

        assert found == 1

    async def test_the_sweep_ignores_an_entry_that_is_still_backing_off(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        _, entry = await a_pending_message(api_client, integration_settings, session, agent_payload)
        await session.execute(
            update(OutboxMessage)
            .where(OutboxMessage.id == entry.id)
            .values(
                status=OutboxStatus.RETRY_WAIT.value,
                available_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        await session.commit()

        assert await sweep_due_deliveries(job_context(integration_settings)) == 0

    async def test_lease_recovery_returns_an_abandoned_delivery(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        _, entry = await a_pending_message(api_client, integration_settings, session, agent_payload)
        claimed = await MessagingRepository(session).claim_outbox(
            entry.id, lease_owner=new_id(), lease_seconds=-1
        )
        assert claimed is not None
        await session.commit()

        recovered = await recover_delivery_leases(job_context(integration_settings))

        assert recovered == 1
        await session.refresh(entry)
        assert entry.status == OutboxStatus.PENDING.value


class TestSchedulingJobs:
    async def test_planning_writes_the_occurrence_a_schedule_owes(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        await a_due_schedule(api_client, session, agent_payload)

        created = await plan_schedules(job_context(integration_settings))

        # The lookahead pre-plans the next instant as well as the due one, so
        # the sweep has nothing to discover when that minute arrives.
        assert created >= 1
        due = await session.scalar(
            select(func.count())
            .select_from(ScheduleOccurrence)
            .where(ScheduleOccurrence.scheduled_for <= datetime.now(UTC))
        )
        assert due == 1

    async def test_planning_twice_writes_nothing_new(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        await a_due_schedule(api_client, session, agent_payload)
        context = job_context(integration_settings)

        assert await plan_schedules(context) >= 1
        assert await plan_schedules(context) == 0

    async def test_firing_an_occurrence_starts_its_run(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        await a_due_schedule(api_client, session, agent_payload)
        context = job_context(integration_settings)
        await plan_schedules(context)
        occurrence = await due_occurrence(session)

        outcome = await fire_schedule_occurrence(context, str(occurrence.id))

        assert outcome == "started"
        await session.refresh(occurrence)
        assert occurrence.status == OccurrenceStatus.STARTED.value
        assert occurrence.run_id is not None

    async def test_firing_the_same_occurrence_twice_starts_one_run(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        await a_due_schedule(api_client, session, agent_payload)
        context = job_context(integration_settings)
        await plan_schedules(context)
        occurrence = await due_occurrence(session)

        assert await fire_schedule_occurrence(context, str(occurrence.id)) == "started"
        assert await fire_schedule_occurrence(context, str(occurrence.id)) == "skipped"

        runs = await session.scalar(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.trigger_type == TriggerType.SCHEDULE.value)
        )
        assert runs == 1

    async def test_a_lookahead_occurrence_cannot_fire_before_its_instant(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        # Planning looks ahead, so a pending occurrence may be for a minute that
        # has not arrived. Claiming it early would fire the schedule ahead of
        # time, which is exactly what the schedule is for.
        await a_due_schedule(api_client, session, agent_payload)
        context = job_context(integration_settings)
        await plan_schedules(context)
        future = (
            await session.scalars(
                select(ScheduleOccurrence).where(
                    ScheduleOccurrence.scheduled_for > datetime.now(UTC)
                )
            )
        ).first()
        assert future is not None, "the lookahead should have planned a future occurrence"

        outcome = await fire_schedule_occurrence(context, str(future.id))

        assert outcome == "skipped"
        await session.refresh(future)
        assert future.status == OccurrenceStatus.PENDING.value

    async def test_firing_an_unknown_occurrence_is_harmless(
        self, integration_settings: Settings
    ) -> None:
        outcome = await fire_schedule_occurrence(
            job_context(integration_settings), str(uuid.uuid4())
        )

        assert outcome == "skipped"

    async def test_the_sweep_finds_an_occurrence_nobody_picked_up(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        await a_due_schedule(api_client, session, agent_payload)
        context = job_context(integration_settings)
        await plan_schedules(context)

        assert await sweep_due_occurrences(context) == 1

    async def test_lease_recovery_returns_an_abandoned_occurrence(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        await a_due_schedule(api_client, session, agent_payload)
        context = job_context(integration_settings)
        await plan_schedules(context)
        occurrence = await due_occurrence(session)
        claimed = await ScheduleRepository(session).claim_occurrence(
            occurrence.id, lease_owner=new_id(), lease_seconds=-1
        )
        assert claimed is not None
        await session.commit()

        recovered = await recover_occurrence_leases(context)

        assert recovered == 1
        await session.refresh(occurrence)
        assert occurrence.status == OccurrenceStatus.PENDING.value


class TestSummaryJob:
    async def test_a_thread_below_the_threshold_is_left_alone(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        turn = await api_client.post(
            f"/api/v1/agents/{agent['id']}/test-turn",
            json={"input": "one turn", "context": {"conversationId": "short"}},
        )
        await run_node(integration_settings, turn.json()["runNodeId"])

        folded = await summarise_conversations(job_context(integration_settings))

        assert folded == 0
        assert await session.scalar(select(func.count()).select_from(ConversationSummary)) == 0

    async def test_a_grown_thread_is_folded_and_bounded(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        for index in range(12):
            turn = await api_client.post(
                f"/api/v1/agents/{agent['id']}/test-turn",
                json={"input": f"turn {index}", "context": {"conversationId": "long"}},
            )
            await run_node(integration_settings, turn.json()["runNodeId"])

        folded = await summarise_conversations(job_context(integration_settings))

        assert folded == 1
        summary = (await session.scalars(select(ConversationSummary))).one()
        assert summary.covered_through_sequence > 0
        remaining = await session.scalar(
            select(func.count()).select_from(Memory).where(Memory.kind == MemoryKind.WORKING.value)
        )
        # The whole point of folding: the thread stops growing.
        assert remaining is not None and remaining < 24
