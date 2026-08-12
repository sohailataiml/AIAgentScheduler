"""Durable execution: leases, idempotency, retries, recovery, and cancellation.

Every test here goes API -> PostgreSQL -> queue -> execution -> events, using
the real database. The behaviours proven are the ones at-least-once delivery
makes possible but must never make observable twice.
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

from yuno.core.config import Settings
from yuno.db.models.event import Event
from yuno.db.models.memory import Memory
from yuno.db.models.run import RunNode, WorkflowRun
from yuno.db.repositories.run import RunRepository
from yuno.domain import event_types
from yuno.domain.enums import RunNodeStatus, RunStatus
from yuno.runtimes.fake import FakeRuntimeAdapter
from yuno.services.execution import ExecutionService

pytestmark = pytest.mark.integration


async def create_agent(client: AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/api/v1/agents", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def start_turn(
    client: AsyncClient,
    agent_id: str,
    text: str = "Explain why durable queues matter",
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    response = await client.post(
        f"/api/v1/agents/{agent_id}/test-turn",
        json={"input": text},
        headers=headers or {},
    )
    assert response.status_code == 202, response.text
    return response.json()


def execution_service(settings: Settings) -> ExecutionService:
    return ExecutionService(settings, FakeRuntimeAdapter())


async def load_node(session: AsyncSession, node_id: uuid.UUID) -> RunNode:
    node = await session.get(RunNode, node_id)
    assert node is not None
    return node


async def load_run(session: AsyncSession, run_id: uuid.UUID) -> WorkflowRun:
    run = await session.get(WorkflowRun, run_id)
    assert run is not None
    return run


async def event_types_for(session: AsyncSession, run_id: uuid.UUID) -> list[str]:
    result = await session.execute(
        select(Event.type).where(Event.run_id == run_id).order_by(Event.sequence)
    )
    return list(result.scalars().all())


class TestHappyPath:
    async def test_command_returns_before_the_turn_runs(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], session: AsyncSession
    ) -> None:
        agent = await create_agent(api_client, agent_payload)

        accepted = await start_turn(api_client, agent["id"])

        node = await load_node(session, uuid.UUID(accepted["runNodeId"]))
        run = await load_run(session, uuid.UUID(accepted["runId"]))
        assert node.status == RunNodeStatus.QUEUED.value
        assert run.status == RunStatus.PENDING.value
        assert accepted["eventsUrl"].endswith(f"runId={accepted['runId']}")

    async def test_execution_persists_the_result_in_postgres(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])

        outcome = await execution_service(integration_settings).execute(
            uuid.UUID(accepted["runNodeId"])
        )

        assert outcome == "succeeded"
        node = await load_node(session, uuid.UUID(accepted["runNodeId"]))
        run = await load_run(session, uuid.UUID(accepted["runId"]))
        assert node.status == RunNodeStatus.SUCCEEDED.value
        assert node.attempt == 1
        assert node.lease_token is None
        assert node.output_json["text"]
        assert run.status == RunStatus.SUCCEEDED.value
        assert run.finished_at is not None

    async def test_the_completed_run_reloads_over_http(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])
        await execution_service(integration_settings).execute(uuid.UUID(accepted["runNodeId"]))

        response = await api_client.get(f"/api/v1/runs/{accepted['runId']}")

        body = response.json()
        assert body["status"] == "succeeded"
        assert len(body["nodes"]) == 1
        assert body["nodes"][0]["outputTokens"] > 0

    async def test_events_tell_the_whole_story_in_order(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])
        await execution_service(integration_settings).execute(uuid.UUID(accepted["runNodeId"]))

        types = await event_types_for(session, uuid.UUID(accepted["runId"]))

        assert types[0] == event_types.RUN_CREATED
        assert types[1] == event_types.NODE_QUEUED
        assert event_types.NODE_STARTED in types
        assert event_types.RUNTIME_DELTA in types
        assert event_types.TOOL_REQUESTED in types
        assert types[-1] == event_types.RUN_SUCCEEDED

    async def test_a_memory_write_is_persisted_with_provenance(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])
        await execution_service(integration_settings).execute(uuid.UUID(accepted["runNodeId"]))

        result = await session.execute(select(Memory).where(Memory.agent_id == agent["id"]))
        memories = list(result.scalars().all())

        assert len(memories) == 1
        assert memories[0].source == "runtime"
        assert memories[0].source_run_id == uuid.UUID(accepted["runId"])

    async def test_a_prior_memory_reaches_the_next_turn(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        await api_client.post(
            f"/api/v1/agents/{agent['id']}/memories",
            json={"content": "Durable queues survive restarts.", "importance": 10},
        )

        accepted = await start_turn(api_client, agent["id"])
        await execution_service(integration_settings).execute(uuid.UUID(accepted["runNodeId"]))

        node = await load_node(session, uuid.UUID(accepted["runNodeId"]))
        assert "Recalled 1 memory item(s)." in node.output_json["text"]


class TestDuplicateDelivery:
    """The Milestone 1 exit criterion: a terminal node never runs twice."""

    async def test_a_redelivered_job_is_a_no_op(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])
        node_id = uuid.UUID(accepted["runNodeId"])

        first = await execution_service(integration_settings).execute(node_id)
        second = await execution_service(integration_settings).execute(node_id)
        third = await execution_service(integration_settings).execute(node_id)

        assert first == "succeeded"
        assert second == "skipped"
        assert third == "skipped"

        node = await load_node(session, node_id)
        assert node.attempt == 1

        succeeded = await session.execute(
            select(func.count())
            .select_from(Event)
            .where(
                Event.run_id == uuid.UUID(accepted["runId"]),
                Event.type == event_types.NODE_SUCCEEDED,
            )
        )
        assert succeeded.scalar_one() == 1

    async def test_concurrent_deliveries_produce_exactly_one_execution(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])
        node_id = uuid.UUID(accepted["runNodeId"])

        outcomes = await asyncio.gather(
            *(execution_service(integration_settings).execute(node_id) for _ in range(4))
        )

        assert outcomes.count("succeeded") == 1
        assert outcomes.count("skipped") == 3
        node = await load_node(session, node_id)
        assert node.attempt == 1

    async def test_a_second_memory_write_is_not_created(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
        integration_settings: Settings,
    ) -> None:
        """Duplicate delivery must not duplicate side effects either."""
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])
        node_id = uuid.UUID(accepted["runNodeId"])

        await execution_service(integration_settings).execute(node_id)
        await execution_service(integration_settings).execute(node_id)

        count = await session.execute(
            select(func.count()).select_from(Memory).where(Memory.agent_id == agent["id"])
        )
        assert count.scalar_one() == 1


class TestStaleWorkers:
    async def test_a_worker_that_lost_its_lease_cannot_commit(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])
        node_id = uuid.UUID(accepted["runNodeId"])

        async with session_factory() as claiming:
            claimed = await RunRepository(claiming).claim(
                node_id, lease_token=uuid.uuid4(), lease_seconds=30
            )
            await claiming.commit()
        assert claimed is not None

        # A different worker's token must not be able to complete the node.
        async with session_factory() as stale:
            committed = await RunRepository(stale).complete(
                node_id, lease_token=uuid.uuid4(), output={"text": "stolen"}
            )
            await stale.commit()

        assert committed is False
        node = await load_node(session, node_id)
        assert node.status == RunNodeStatus.RUNNING.value

    async def test_an_expired_lease_is_reclaimed_and_can_run_again(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])
        node_id = uuid.UUID(accepted["runNodeId"])

        # Simulate a worker that died mid-turn: claimed, then never finished.
        async with session_factory() as claiming:
            await RunRepository(claiming).claim(node_id, lease_token=uuid.uuid4(), lease_seconds=-1)
            await claiming.commit()

        async with session_factory() as sweeping:
            reclaimed = list(await RunRepository(sweeping).reclaim_expired_leases())
            await sweeping.commit()

        assert node_id in reclaimed
        outcome = await execution_service(integration_settings).execute(node_id)

        assert outcome == "succeeded"
        node = await load_node(session, node_id)
        assert node.attempt == 2  # the abandoned attempt still counted

    async def test_the_original_worker_cannot_commit_after_reclaim(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])
        node_id = uuid.UUID(accepted["runNodeId"])
        original_token = uuid.uuid4()

        async with session_factory() as claiming:
            await RunRepository(claiming).claim(
                node_id, lease_token=original_token, lease_seconds=-1
            )
            await claiming.commit()
        async with session_factory() as sweeping:
            await RunRepository(sweeping).reclaim_expired_leases()
            await sweeping.commit()

        async with session_factory() as late:
            committed = await RunRepository(late).complete(
                node_id, lease_token=original_token, output={"text": "late"}
            )
            await late.commit()

        assert committed is False


class TestRetries:
    @pytest.fixture
    def retryable_payload(self, agent_payload: dict[str, Any]) -> dict[str, Any]:
        return {**agent_payload, "runtime": {"timeoutSeconds": 30, "maxAttempts": 2}}

    async def test_a_retryable_failure_schedules_a_backoff(
        self,
        api_client: AsyncClient,
        retryable_payload: dict[str, Any],
        session: AsyncSession,
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, retryable_payload)
        accepted = await start_turn(api_client, agent["id"], text="do it [[unavailable]]")

        outcome = await execution_service(integration_settings).execute(
            uuid.UUID(accepted["runNodeId"])
        )

        assert outcome == "retry_scheduled"
        node = await load_node(session, uuid.UUID(accepted["runNodeId"]))
        assert node.status == RunNodeStatus.RETRY_WAIT.value
        assert node.available_at is not None
        assert node.error_code == "runtime_unavailable"

    async def test_a_node_in_backoff_refuses_to_be_claimed_early(
        self,
        api_client: AsyncClient,
        retryable_payload: dict[str, Any],
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, retryable_payload)
        accepted = await start_turn(api_client, agent["id"], text="do it [[unavailable]]")
        node_id = uuid.UUID(accepted["runNodeId"])
        await execution_service(integration_settings).execute(node_id)

        immediate = await execution_service(integration_settings).execute(node_id)

        assert immediate == "skipped"

    async def test_exhausted_attempts_fail_the_run(
        self,
        api_client: AsyncClient,
        retryable_payload: dict[str, Any],
        session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, retryable_payload)
        accepted = await start_turn(api_client, agent["id"], text="do it [[unavailable]]")
        node_id = uuid.UUID(accepted["runNodeId"])

        await execution_service(integration_settings).execute(node_id)
        # Fast-forward the backoff instead of sleeping through it.
        async with session_factory() as ready:
            node = await load_node(ready, node_id)
            node.available_at = datetime.now(UTC) - timedelta(seconds=1)
            await ready.commit()

        second = await execution_service(integration_settings).execute(node_id)

        assert second == "failed"
        node = await load_node(session, node_id)
        run = await load_run(session, uuid.UUID(accepted["runId"]))
        assert node.status == RunNodeStatus.FAILED.value
        assert node.attempt == 2
        assert run.status == RunStatus.FAILED.value
        assert run.error_code == "runtime_unavailable"

    async def test_a_non_retryable_failure_fails_immediately(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"], text="do it [[fail]]")

        outcome = await execution_service(integration_settings).execute(
            uuid.UUID(accepted["runNodeId"])
        )

        assert outcome == "failed"
        node = await load_node(session, uuid.UUID(accepted["runNodeId"]))
        assert node.attempt == 1  # not retried despite maxAttempts being 3
        assert node.error_code == "runtime_rejected"


class TestRecoverySweeps:
    async def test_a_stranded_queued_node_is_found(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """The enqueue failed, but the durable row still says `queued`."""
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])
        node_id = uuid.UUID(accepted["runNodeId"])

        async with session_factory() as ageing:
            node = await load_node(ageing, node_id)
            node.queued_at = datetime.now(UTC) - timedelta(minutes=5)
            await ageing.commit()

        async with session_factory() as sweeping:
            stranded = list(
                await RunRepository(sweeping).find_unstarted_queued_nodes(
                    older_than=datetime.now(UTC) - timedelta(seconds=90)
                )
            )

        assert node_id in stranded

    async def test_a_running_node_is_not_treated_as_stranded(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])
        node_id = uuid.UUID(accepted["runNodeId"])

        async with session_factory() as claiming:
            await RunRepository(claiming).claim(
                node_id, lease_token=uuid.uuid4(), lease_seconds=300
            )
            node = await load_node(claiming, node_id)
            node.queued_at = datetime.now(UTC) - timedelta(minutes=5)
            await claiming.commit()

        async with session_factory() as sweeping:
            stranded = list(
                await RunRepository(sweeping).find_unstarted_queued_nodes(
                    older_than=datetime.now(UTC)
                )
            )

        assert node_id not in stranded

    async def test_due_retries_are_returned_to_the_queue(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, {**agent_payload, "runtime": {"maxAttempts": 3}})
        accepted = await start_turn(api_client, agent["id"], text="do it [[unavailable]]")
        node_id = uuid.UUID(accepted["runNodeId"])
        await execution_service(integration_settings).execute(node_id)

        async with session_factory() as ready:
            node = await load_node(ready, node_id)
            node.available_at = datetime.now(UTC) - timedelta(seconds=1)
            await ready.commit()

        async with session_factory() as sweeping:
            repository = RunRepository(sweeping)
            due = list(await repository.find_due_retries())
            requeued = await repository.mark_queued(node_id)
            await sweeping.commit()

        assert node_id in due
        assert requeued is True


class TestCancellation:
    async def test_cancelling_before_execution_stops_the_node(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])

        cancelled = await api_client.post(f"/api/v1/runs/{accepted['runId']}/cancel")
        outcome = await execution_service(integration_settings).execute(
            uuid.UUID(accepted["runNodeId"])
        )

        assert cancelled.status_code == 200
        assert cancelled.json()["cancelRequested"] is True
        assert outcome == "skipped"
        node = await load_node(session, uuid.UUID(accepted["runNodeId"]))
        assert node.status == RunNodeStatus.CANCELLED.value

    async def test_cancelling_a_finished_run_reports_no_change(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])
        await execution_service(integration_settings).execute(uuid.UUID(accepted["runNodeId"]))

        response = await api_client.post(f"/api/v1/runs/{accepted['runId']}/cancel")

        assert response.json()["cancelRequested"] is False
        assert response.json()["status"] == "succeeded"


class TestIdempotency:
    async def test_the_same_key_and_body_returns_the_original_run(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        headers = {"Idempotency-Key": "turn-1"}

        first = await start_turn(api_client, agent["id"], headers=headers)
        second = await start_turn(api_client, agent["id"], headers=headers)

        assert first["runId"] == second["runId"]
        count = await session.execute(select(func.count()).select_from(WorkflowRun))
        assert count.scalar_one() == 1

    async def test_the_same_key_with_a_different_body_conflicts(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        headers = {"Idempotency-Key": "turn-1"}
        await start_turn(api_client, agent["id"], text="first", headers=headers)

        response = await api_client.post(
            f"/api/v1/agents/{agent['id']}/test-turn",
            json={"input": "second"},
            headers=headers,
        )

        assert response.status_code == 409
        assert response.json()["code"] == "idempotency_key_reused"

    async def test_different_keys_start_different_runs(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], session: AsyncSession
    ) -> None:
        agent = await create_agent(api_client, agent_payload)

        first = await start_turn(api_client, agent["id"], headers={"Idempotency-Key": "a"})
        second = await start_turn(api_client, agent["id"], headers={"Idempotency-Key": "b"})

        assert first["runId"] != second["runId"]
        count = await session.execute(select(func.count()).select_from(WorkflowRun))
        assert count.scalar_one() == 2


class TestGuardrailsAtCommandTime:
    async def test_oversized_input_is_rejected_before_anything_is_queued(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], session: AsyncSession
    ) -> None:
        payload = {**agent_payload, "guardrails": {"maxInputChars": 20}}
        agent = await create_agent(api_client, payload)

        response = await api_client.post(
            f"/api/v1/agents/{agent['id']}/test-turn",
            json={"input": "x" * 100},
        )

        assert response.status_code == 422
        count = await session.execute(select(func.count()).select_from(WorkflowRun))
        assert count.scalar_one() == 0

    async def test_a_disabled_agent_cannot_run(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        await api_client.patch(f"/api/v1/agents/{agent['id']}", json={"status": "disabled"})

        response = await api_client.post(
            f"/api/v1/agents/{agent['id']}/test-turn", json={"input": "hello"}
        )

        assert response.status_code == 409

    async def test_output_is_truncated_to_the_configured_limit(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session: AsyncSession,
        integration_settings: Settings,
    ) -> None:
        payload = {**agent_payload, "guardrails": {"maxOutputChars": 20}}
        agent = await create_agent(api_client, payload)
        accepted = await start_turn(api_client, agent["id"])

        await execution_service(integration_settings).execute(uuid.UUID(accepted["runNodeId"]))

        node = await load_node(session, uuid.UUID(accepted["runNodeId"]))
        assert len(node.output_json["text"]) == 20
        assert node.output_json["truncated"] is True


class TestQueueRoundTrip:
    """Redis carries the job; PostgreSQL decides whether it runs."""

    async def test_starting_a_turn_enqueues_exactly_one_job(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        from yuno.core.redis import get_arq_pool
        from yuno.workers.queues import JOBS_QUEUE

        pool = await get_arq_pool()
        await pool.delete(JOBS_QUEUE)

        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])

        depth = await pool.zcard(JOBS_QUEUE)
        assert depth == 1
        assert accepted["runNodeId"]

    async def test_the_job_function_executes_the_node(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], session: AsyncSession
    ) -> None:
        from yuno.workers.jobs.execution import execute_run_node

        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])

        outcome = await execute_run_node({}, accepted["runNodeId"])

        assert outcome == "succeeded"
        node = await load_node(session, uuid.UUID(accepted["runNodeId"]))
        assert node.status == RunNodeStatus.SUCCEEDED.value

    async def test_a_redelivered_job_function_call_is_a_no_op(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], session: AsyncSession
    ) -> None:
        from yuno.workers.jobs.execution import execute_run_node

        agent = await create_agent(api_client, agent_payload)
        accepted = await start_turn(api_client, agent["id"])

        first = await execute_run_node({}, accepted["runNodeId"])
        second = await execute_run_node({}, accepted["runNodeId"])

        assert (first, second) == ("succeeded", "skipped")
        node = await load_node(session, uuid.UUID(accepted["runNodeId"]))
        assert node.attempt == 1
