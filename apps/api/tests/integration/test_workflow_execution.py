"""Workflow execution semantics against a real PostgreSQL.

Covers the behaviours that only exist once a graph is running: conditional
routing, parallel branches, merge readiness, bounded rejection loops, the
difference between a runtime retry and a workflow iteration, and the reliability
guarantees around all of it.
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

from tests.integration.workflow_helpers import (
    create_agent,
    create_workflow,
    drain,
    executor,
    node_history,
    pending_node_ids,
    publish,
    start_run,
)
from yuno.core.config import Settings
from yuno.db.models.event import Event
from yuno.db.models.run import RunNode, WorkflowRun
from yuno.db.models.workflow import ChannelOutput, RunEdge, RunLoopCounter
from yuno.db.repositories.run import RunRepository
from yuno.domain import event_types
from yuno.domain.enums import RunNodeStatus, RunStatus

pytestmark = pytest.mark.integration

APPROVE_BRANCH = {"type": "otherwise"}
REJECT_BRANCH = {
    "type": "expression",
    "path": "$.output.data.decision",
    "operator": "eq",
    "value": "reject",
}


# --- definitions ----------------------------------------------------------


def linear(agent_a: str, agent_b: str, **limits: Any) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "nodes": [
            {"id": "start", "type": "trigger", "config": {}},
            {"id": "researcher", "type": "agent", "config": {"agentId": agent_a}},
            {
                "id": "writer",
                "type": "agent",
                "config": {"agentId": agent_b, "inputTemplate": "Write up: {researcher}"},
            },
            {"id": "done", "type": "end", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "researcher"},
            {"id": "e2", "source": "researcher", "target": "writer"},
            {"id": "e3", "source": "writer", "target": "done"},
        ],
        "limits": {"maxNodeExecutions": 20, "maxRunSeconds": 300, **limits},
    }


def rejection_loop(
    agent_a: str, agent_b: str, *, revise_until: int = 1, max_iterations: int = 3
) -> dict[str, Any]:
    """researcher -> writer -> review router, looping back until approved."""
    return {
        "schemaVersion": 1,
        "nodes": [
            {"id": "start", "type": "trigger", "config": {}},
            {
                "id": "researcher",
                "type": "agent",
                "config": {
                    "agentId": agent_a,
                    "inputTemplate": "Research (iteration={iteration}): {input}",
                },
            },
            {
                "id": "writer",
                "type": "agent",
                "config": {
                    "agentId": agent_b,
                    "inputTemplate": (
                        f"[[revise-until:{revise_until}]] iteration={{iteration}} "
                        "draft from {researcher}"
                    ),
                },
            },
            {"id": "review", "type": "router", "config": {}},
            {"id": "done", "type": "end", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "researcher"},
            {"id": "e2", "source": "researcher", "target": "writer"},
            {"id": "e3", "source": "writer", "target": "review"},
            {
                "id": "e4",
                "source": "review",
                "target": "researcher",
                "condition": REJECT_BRANCH,
                "loop": {"maxIterations": max_iterations},
            },
            {"id": "e5", "source": "review", "target": "done", "condition": APPROVE_BRANCH},
        ],
        "limits": {"maxNodeExecutions": 30, "maxRunSeconds": 300},
    }


def parallel_merge(agent_a: str, agent_b: str) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "nodes": [
            {"id": "start", "type": "trigger", "config": {}},
            {"id": "left", "type": "agent", "config": {"agentId": agent_a}},
            {"id": "right", "type": "agent", "config": {"agentId": agent_b}},
            {"id": "join", "type": "merge", "config": {"sources": ["left", "right"]}},
            {"id": "send", "type": "telegram_output", "config": {"chatSource": "trigger"}},
            {"id": "done", "type": "end", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "left"},
            {"id": "e2", "source": "start", "target": "right"},
            {"id": "e3", "source": "left", "target": "join"},
            {"id": "e4", "source": "right", "target": "join"},
            {"id": "e5", "source": "join", "target": "send"},
            {"id": "e6", "source": "send", "target": "done"},
        ],
        "limits": {"maxNodeExecutions": 20, "maxRunSeconds": 300},
    }


def router_then_merge(agent_a: str, agent_b: str) -> dict[str, Any]:
    """A router picks one branch; the merge downstream must not wait forever."""
    return {
        "schemaVersion": 1,
        "nodes": [
            {"id": "start", "type": "trigger", "config": {}},
            {"id": "pick", "type": "router", "config": {}},
            {"id": "left", "type": "agent", "config": {"agentId": agent_a}},
            {"id": "right", "type": "agent", "config": {"agentId": agent_b}},
            {"id": "join", "type": "merge", "config": {}},
            {"id": "done", "type": "end", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "pick"},
            {
                "id": "e2",
                "source": "pick",
                "target": "left",
                "condition": {
                    "type": "expression",
                    "path": "$.input.input",
                    "operator": "contains",
                    "value": "left",
                },
            },
            {"id": "e3", "source": "pick", "target": "right", "condition": APPROVE_BRANCH},
            {"id": "e4", "source": "left", "target": "join"},
            {"id": "e5", "source": "right", "target": "join"},
            {"id": "e6", "source": "join", "target": "done"},
        ],
        "limits": {"maxNodeExecutions": 20, "maxRunSeconds": 300},
    }


# --- fixtures -------------------------------------------------------------


@pytest.fixture
async def two_agents(api_client: AsyncClient, agent_payload: dict[str, Any]) -> tuple[str, str]:
    first = await create_agent(api_client, {**agent_payload, "slug": "researcher"})
    second = await create_agent(api_client, {**agent_payload, "slug": "writer"})
    return first["id"], second["id"]


async def published_run(
    api_client: AsyncClient, slug: str, definition: dict[str, Any], text: str = "brief"
) -> tuple[str, str]:
    workflow = await create_workflow(api_client, slug, definition)
    await publish(api_client, workflow["id"])
    accepted = await start_run(api_client, workflow["id"], text)
    return workflow["id"], accepted["runId"]


async def load_run(session: AsyncSession, run_id: uuid.UUID) -> WorkflowRun:
    run = await session.get(WorkflowRun, run_id)
    assert run is not None
    return run


async def event_types_for(session: AsyncSession, run_id: uuid.UUID) -> list[str]:
    result = await session.execute(
        select(Event.type).where(Event.run_id == run_id).order_by(Event.sequence)
    )
    return list(result.scalars().all())


# --- tests ----------------------------------------------------------------


class TestLinearExecution:
    async def test_two_agents_run_in_order_and_the_run_succeeds(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))

        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))
            history = await node_history(session, uuid.UUID(run_id))

        assert run.status == RunStatus.SUCCEEDED.value
        assert [key for key, _, _ in history] == ["start", "researcher", "writer", "done"]
        assert {status for _, _, status in history} == {RunNodeStatus.SUCCEEDED.value}

    async def test_the_second_agent_receives_the_first_agents_output(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))

        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            result = await session.execute(
                select(RunNode).where(
                    RunNode.run_id == uuid.UUID(run_id), RunNode.node_key == "writer"
                )
            )
            writer = result.scalar_one()

        assert "researcher" in writer.input_json["upstream"]
        assert writer.input_json["upstream"]["researcher"]["text"]

    async def test_edge_resolutions_are_recorded_for_the_overlay(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))

        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            result = await session.execute(
                select(RunEdge.edge_id, RunEdge.resolution).where(
                    RunEdge.run_id == uuid.UUID(run_id)
                )
            )
            resolutions = dict(result.all())

        assert resolutions == {"e1": "taken", "e2": "taken", "e3": "taken"}

    async def test_the_run_reloads_over_http_with_its_graph(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))
        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        body = (await api_client.get(f"/api/v1/runs/{run_id}")).json()

        assert body["status"] == "succeeded"
        assert len(body["nodes"]) == 4
        assert len(body["definition"]["nodes"]) == 4
        assert body["workflowVersion"] == 1


class TestRejectionLoop:
    async def test_one_revision_cycle_then_success(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(
            api_client, "loop", rejection_loop(*two_agents, revise_until=1)
        )

        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))
            history = await node_history(session, uuid.UUID(run_id))

        assert run.status == RunStatus.SUCCEEDED.value
        # The loop ran twice, and each pass is its own immutable execution.
        assert ("researcher", 0, "succeeded") in history
        assert ("researcher", 1, "succeeded") in history
        assert ("writer", 0, "succeeded") in history
        assert ("writer", 1, "succeeded") in history
        assert ("done", 0, "succeeded") in history

    async def test_each_iteration_keeps_its_own_output(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        """A revision must not overwrite the rejected draft."""
        _, run_id = await published_run(
            api_client, "loop", rejection_loop(*two_agents, revise_until=1)
        )
        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            result = await session.execute(
                select(RunNode)
                .where(RunNode.run_id == uuid.UUID(run_id), RunNode.node_key == "writer")
                .order_by(RunNode.iteration)
            )
            drafts = list(result.scalars().all())

        assert [draft.iteration for draft in drafts] == [0, 1]
        assert drafts[0].output_json["data"]["decision"] == "reject"
        assert drafts[1].output_json["data"]["decision"] == "approve"
        assert drafts[0].output_json["text"] != drafts[1].output_json["text"]

    async def test_the_loop_counter_is_persisted(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(
            api_client, "loop", rejection_loop(*two_agents, revise_until=1)
        )
        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            result = await session.execute(
                select(RunLoopCounter).where(RunLoopCounter.run_id == uuid.UUID(run_id))
            )
            counters = list(result.scalars().all())

        assert len(counters) == 1
        assert counters[0].iteration == 1
        assert counters[0].max_iterations == 3

    async def test_exceeding_the_bound_fails_the_run(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        """A loop that never approves stops at maxIterations rather than spinning."""
        _, run_id = await published_run(
            api_client,
            "loop",
            rejection_loop(*two_agents, revise_until=99, max_iterations=2),
        )

        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))
            history = await node_history(session, uuid.UUID(run_id))

        assert run.status == RunStatus.FAILED.value
        assert run.error_code == "workflow_iteration_limit"
        assert max(iteration for _, iteration, _ in history) == 2

    async def test_loop_iteration_events_are_emitted(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(
            api_client, "loop", rejection_loop(*two_agents, revise_until=1)
        )
        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            types = await event_types_for(session, uuid.UUID(run_id))

        assert event_types.LOOP_ITERATION in types
        assert event_types.EDGE_TAKEN in types


class TestRuntimeRetryVersusIteration:
    async def test_a_runtime_retry_does_not_advance_the_workflow_iteration(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        """Attempt and iteration are different counters and must stay separate."""
        agent = await create_agent(
            api_client,
            {**agent_payload, "slug": "flaky", "runtime": {"maxAttempts": 3}},
        )
        definition = {
            "schemaVersion": 1,
            "nodes": [
                {"id": "start", "type": "trigger", "config": {}},
                {
                    "id": "work",
                    "type": "agent",
                    "config": {"agentId": agent["id"], "inputTemplate": "[[unavailable]] go"},
                },
                {"id": "done", "type": "end", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "start", "target": "work"},
                {"id": "e2", "source": "work", "target": "done"},
            ],
            "limits": {"maxNodeExecutions": 10, "maxRunSeconds": 300},
        }
        _, run_id = await published_run(api_client, "retrying", definition)

        service = executor(integration_settings)
        async with session_factory() as session:
            ready = await pending_node_ids(session, uuid.UUID(run_id))
        await service.execute(ready[0])  # trigger
        async with session_factory() as session:
            ready = await pending_node_ids(session, uuid.UUID(run_id))
        first = await service.execute(ready[0])

        async with session_factory() as session:
            result = await session.execute(
                select(RunNode).where(
                    RunNode.run_id == uuid.UUID(run_id), RunNode.node_key == "work"
                )
            )
            nodes = list(result.scalars().all())

        assert first == "retry_scheduled"
        assert len(nodes) == 1
        assert nodes[0].attempt == 1
        assert nodes[0].iteration == 0
        assert nodes[0].status == RunNodeStatus.RETRY_WAIT.value

    async def test_exhausted_attempts_fail_the_whole_run(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(
            api_client, {**agent_payload, "slug": "doomed", "runtime": {"maxAttempts": 1}}
        )
        definition = {
            "schemaVersion": 1,
            "nodes": [
                {"id": "start", "type": "trigger", "config": {}},
                {
                    "id": "work",
                    "type": "agent",
                    "config": {"agentId": agent["id"], "inputTemplate": "[[fail]] go"},
                },
                {"id": "done", "type": "end", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "start", "target": "work"},
                {"id": "e2", "source": "work", "target": "done"},
            ],
        }
        _, run_id = await published_run(api_client, "doomed", definition)

        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))

        assert run.status == RunStatus.FAILED.value
        assert run.error_code == "runtime_rejected"


class TestParallelAndMerge:
    async def test_both_branches_run_and_the_merge_waits_for_both(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "fan", parallel_merge(*two_agents))

        service = executor(integration_settings)
        async with session_factory() as session:
            ready = await pending_node_ids(session, uuid.UUID(run_id))
        await service.execute(ready[0])  # trigger fans out

        async with session_factory() as session:
            after_trigger = await pending_node_ids(session, uuid.UUID(run_id))
        assert len(after_trigger) == 2, "the trigger should start both branches"

        # Finish one branch; the merge must not exist yet.
        await service.execute(after_trigger[0])
        async with session_factory() as session:
            history = await node_history(session, uuid.UUID(run_id))
        assert "join" not in {key for key, _, _ in history}

        await service.execute(after_trigger[1])
        async with session_factory() as session:
            history = await node_history(session, uuid.UUID(run_id))
        assert "join" in {key for key, _, _ in history}

    async def test_the_merge_combines_both_branches_by_source_key(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "fan", parallel_merge(*two_agents))
        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))
            result = await session.execute(
                select(RunNode).where(
                    RunNode.run_id == uuid.UUID(run_id), RunNode.node_key == "join"
                )
            )
            join = result.scalar_one()

        assert run.status == RunStatus.SUCCEEDED.value
        assert join.output_json["data"]["sources"] == ["left", "right"]
        assert "[left]" in join.output_json["text"]
        assert "[right]" in join.output_json["text"]

    async def test_the_telegram_output_node_records_a_pending_message(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        """Milestone 2 persists what would be sent; delivery is a later milestone."""
        _, run_id = await published_run(api_client, "fan", parallel_merge(*two_agents))
        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            result = await session.execute(
                select(ChannelOutput).where(ChannelOutput.run_id == uuid.UUID(run_id))
            )
            outputs = list(result.scalars().all())

        assert len(outputs) == 1
        assert outputs[0].channel == "telegram"
        assert outputs[0].status == "pending"
        assert outputs[0].body

    async def test_a_declined_branch_does_not_stall_the_merge(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        """Dead-path elimination: the merge proceeds on the branch that fired."""
        _, run_id = await published_run(
            api_client, "choice", router_then_merge(*two_agents), text="go right please"
        )

        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))
            history = await node_history(session, uuid.UUID(run_id))
            result = await session.execute(
                select(RunEdge.edge_id, RunEdge.resolution).where(
                    RunEdge.run_id == uuid.UUID(run_id)
                )
            )
            resolutions = dict(result.all())

        keys = {key for key, _, _ in history}
        assert run.status == RunStatus.SUCCEEDED.value
        assert "right" in keys
        assert "left" not in keys, "the declined branch must never execute"
        assert resolutions["e2"] == "skipped"
        assert resolutions["e4"] == "skipped", "the dead path propagates to the merge"
        assert "join" in keys


class TestGlobalLimits:
    async def test_exceeding_max_node_executions_fails_the_run(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        definition = rejection_loop(*two_agents, revise_until=99, max_iterations=10)
        definition["limits"]["maxNodeExecutions"] = 6
        _, run_id = await published_run(api_client, "capped", definition)

        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))
            count = await session.execute(
                select(func.count()).select_from(RunNode).where(RunNode.run_id == uuid.UUID(run_id))
            )

        assert run.status == RunStatus.FAILED.value
        assert run.error_code == "workflow_node_limit"
        assert count.scalar_one() <= 6

    async def test_a_run_past_its_deadline_times_out(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "slowflow", linear(*two_agents))

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))
            run.deadline_at = datetime.now(UTC) - timedelta(seconds=1)
            await session.commit()

        outcome = await executor(integration_settings).execute(
            await _first_ready(session_factory, run_id)
        )

        async with session_factory() as session:
            node = await session.get(RunNode, await _first_node_id(session, run_id))

        assert outcome == "skipped"
        assert node is not None
        assert node.status == RunNodeStatus.TIMED_OUT.value

    async def test_the_deadline_sweeper_finishes_an_overdue_run(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        from yuno.workers.jobs.recovery import enforce_run_deadlines

        _, run_id = await published_run(api_client, "slowflow", linear(*two_agents))
        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))
            run.deadline_at = datetime.now(UTC) - timedelta(seconds=1)
            await session.commit()

        swept = await enforce_run_deadlines({})

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))

        assert swept == 1
        assert run.status == RunStatus.TIMED_OUT.value
        assert run.error_code == "run_deadline_exceeded"


class TestReliability:
    async def test_a_redelivered_job_never_advances_the_graph_twice(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))
        node_id = await _first_ready(session_factory, run_id)

        first = await executor(integration_settings).execute(node_id)
        second = await executor(integration_settings).execute(node_id)

        async with session_factory() as session:
            history = await node_history(session, uuid.UUID(run_id))
            count = await session.execute(
                select(func.count()).select_from(RunEdge).where(RunEdge.run_id == uuid.UUID(run_id))
            )

        assert (first, second) == ("succeeded", "skipped")
        assert [key for key, _, _ in history] == ["start", "researcher"]
        assert count.scalar_one() == 1, "the edge must resolve exactly once"

    async def test_concurrent_claims_produce_one_execution(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))
        node_id = await _first_ready(session_factory, run_id)

        outcomes = await asyncio.gather(
            *(executor(integration_settings).execute(node_id) for _ in range(4))
        )

        assert outcomes.count("succeeded") == 1
        assert outcomes.count("skipped") == 3

    async def test_a_crashed_worker_is_recovered_and_the_graph_continues(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))
        node_id = await _first_ready(session_factory, run_id)

        # A worker claimed the node and died before settling.
        async with session_factory() as session:
            await RunRepository(session).claim(node_id, lease_token=uuid.uuid4(), lease_seconds=-1)
            await session.commit()

        async with session_factory() as session:
            reclaimed = list(await RunRepository(session).reclaim_expired_leases())
            await session.commit()

        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))

        assert node_id in reclaimed
        assert run.status == RunStatus.SUCCEEDED.value

    async def test_a_stale_worker_cannot_settle_after_reclaim(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))
        node_id = await _first_ready(session_factory, run_id)
        original_token = uuid.uuid4()

        async with session_factory() as session:
            await RunRepository(session).claim(
                node_id, lease_token=original_token, lease_seconds=-1
            )
            await session.commit()
        async with session_factory() as session:
            await RunRepository(session).reclaim_expired_leases()
            await session.commit()

        async with session_factory() as late:
            committed = await RunRepository(late).complete(
                node_id, lease_token=original_token, output={"text": "late"}
            )
            await late.commit()

        assert committed is False

    async def test_an_enqueue_failure_is_recovered_by_the_sweep(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        """The durable row says queued even when Redis never heard about it."""
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))
        node_id = await _first_ready(session_factory, run_id)

        async with session_factory() as session:
            node = await session.get(RunNode, node_id)
            assert node is not None
            node.queued_at = datetime.now(UTC) - timedelta(minutes=5)
            await session.commit()

        async with session_factory() as session:
            stranded = list(
                await RunRepository(session).find_unstarted_queued_nodes(
                    older_than=datetime.now(UTC) - timedelta(seconds=90)
                )
            )

        assert node_id in stranded

    async def test_idempotent_run_creation(
        self, api_client: AsyncClient, two_agents: tuple[str, str], session: AsyncSession
    ) -> None:
        workflow = await create_workflow(api_client, "flow", linear(*two_agents))
        await publish(api_client, workflow["id"])
        headers = {"Idempotency-Key": "run-1"}

        first = await start_run(api_client, workflow["id"], "brief", headers)
        second = await start_run(api_client, workflow["id"], "brief", headers)

        count = await session.execute(select(func.count()).select_from(WorkflowRun))
        assert first["runId"] == second["runId"]
        assert count.scalar_one() == 1

    async def test_the_same_key_with_a_different_body_conflicts(
        self, api_client: AsyncClient, two_agents: tuple[str, str]
    ) -> None:
        workflow = await create_workflow(api_client, "flow", linear(*two_agents))
        await publish(api_client, workflow["id"])
        headers = {"Idempotency-Key": "run-1"}
        await start_run(api_client, workflow["id"], "first", headers)

        response = await api_client.post(
            f"/api/v1/workflows/{workflow['id']}/runs",
            json={"input": "second"},
            headers=headers,
        )

        assert response.status_code == 409
        assert response.json()["code"] == "idempotency_key_reused"


class TestCancellation:
    async def test_cancelling_before_execution_stops_the_run(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))

        cancelled = await api_client.post(f"/api/v1/runs/{run_id}/cancel")
        node_id = await _first_node_id_any(session_factory, run_id)
        outcome = await executor(integration_settings).execute(node_id)

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))

        assert cancelled.json()["cancelRequested"] is True
        assert outcome == "skipped"
        assert run.status == RunStatus.CANCELLED.value

    async def test_cancelling_mid_graph_stops_further_nodes(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))
        service = executor(integration_settings)

        await service.execute(await _first_ready(session_factory, run_id))  # trigger
        await api_client.post(f"/api/v1/runs/{run_id}/cancel")

        async with session_factory() as session:
            remaining = await pending_node_ids(session, uuid.UUID(run_id))
        for node_id in remaining:
            await service.execute(node_id)

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))
            history = await node_history(session, uuid.UUID(run_id))

        assert run.status == RunStatus.CANCELLED.value
        assert "writer" not in {key for key, _, _ in history}


class TestRetry:
    async def test_retrying_a_failed_run_starts_a_linked_run(
        self,
        api_client: AsyncClient,
        agent_payload: dict[str, Any],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        agent = await create_agent(
            api_client, {**agent_payload, "slug": "doomed", "runtime": {"maxAttempts": 1}}
        )
        definition = {
            "schemaVersion": 1,
            "nodes": [
                {"id": "start", "type": "trigger", "config": {}},
                {
                    "id": "work",
                    "type": "agent",
                    "config": {"agentId": agent["id"], "inputTemplate": "[[fail]] go"},
                },
                {"id": "done", "type": "end", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "start", "target": "work"},
                {"id": "e2", "source": "work", "target": "done"},
            ],
        }
        _, run_id = await published_run(api_client, "doomed", definition)
        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        response = await api_client.post(f"/api/v1/runs/{run_id}/retry")

        assert response.status_code == 202
        retry_id = response.json()["runId"]
        assert retry_id != run_id

        async with session_factory() as session:
            retried = await load_run(session, uuid.UUID(retry_id))
        assert retried.retry_of_run_id == uuid.UUID(run_id)

    async def test_an_unfinished_run_cannot_be_retried(
        self, api_client: AsyncClient, two_agents: tuple[str, str]
    ) -> None:
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))

        response = await api_client.post(f"/api/v1/runs/{run_id}/retry")

        assert response.status_code == 409


class TestEventStream:
    async def test_the_event_log_narrates_the_whole_graph(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "flow", linear(*two_agents))
        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            types = await event_types_for(session, uuid.UUID(run_id))

        assert types[0] == event_types.RUN_CREATED
        assert types[-1] == event_types.RUN_SUCCEEDED
        for expected in (
            event_types.NODE_QUEUED,
            event_types.NODE_STARTED,
            event_types.EDGE_TAKEN,
            event_types.NODE_SUCCEEDED,
        ):
            assert expected in types

    async def test_sse_replay_yields_each_event_once(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        from tests.integration.test_sse import parse_frames

        _, run_id = await published_run(api_client, "flow", linear(*two_agents))
        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with api_client.stream(
            "GET", "/api/v1/events/stream", params={"runId": run_id}
        ) as response:
            frames = parse_frames("".join([chunk async for chunk in response.aiter_text()]))

        resume_from = frames[2]["id"]
        async with api_client.stream(
            "GET",
            "/api/v1/events/stream",
            params={"runId": run_id},
            headers={"Last-Event-ID": resume_from},
        ) as second:
            resumed = parse_frames("".join([chunk async for chunk in second.aiter_text()]))

        ids = [int(frame["id"]) for frame in frames]
        assert ids == sorted(set(ids))
        assert [frame["id"] for frame in resumed] == [frame["id"] for frame in frames[3:]]


# --- helpers --------------------------------------------------------------


async def _first_ready(session_factory: Any, run_id: str) -> uuid.UUID:
    async with session_factory() as session:
        ready = await pending_node_ids(session, uuid.UUID(run_id))
    assert ready, "expected a queued node"
    return ready[0]


async def _first_node_id(session: AsyncSession, run_id: str) -> uuid.UUID:
    result = await session.execute(
        select(RunNode.id)
        .where(RunNode.run_id == uuid.UUID(run_id))
        .order_by(RunNode.created_at)
        .limit(1)
    )
    return result.scalar_one()


async def _first_node_id_any(session_factory: Any, run_id: str) -> uuid.UUID:
    async with session_factory() as session:
        return await _first_node_id(session, run_id)


class TestLoopExitDownstream:
    """A node after a loop exit must survive the rejected laps.

    Regression: the exit edge is declined on every lap that rejects. Treating
    its target as a dead path on the first lap claimed the edge resolution, so
    the approving lap could never start the rest of the graph.
    """

    def definition(self, agent_a: str, agent_b: str) -> dict[str, Any]:
        graph = rejection_loop(agent_a, agent_b, revise_until=1, max_iterations=3)
        graph["nodes"].append(
            {"id": "send", "type": "telegram_output", "config": {"chatSource": "trigger"}}
        )
        for edge in graph["edges"]:
            if edge["id"] == "e5":
                edge["target"] = "send"
        graph["edges"].append({"id": "e6", "source": "send", "target": "done"})
        return graph

    async def test_the_node_after_the_loop_exit_runs_once_approved(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "exit-flow", self.definition(*two_agents))

        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            run = await load_run(session, uuid.UUID(run_id))
            history = await node_history(session, uuid.UUID(run_id))

        keys = [key for key, _, _ in history]
        assert run.status == RunStatus.SUCCEEDED.value, run.error_code
        assert "send" in keys
        assert "done" in keys
        # The reply is produced once, after the approving lap - not on every lap.
        assert keys.count("send") == 1

    async def test_the_reply_is_recorded_from_the_approved_draft(
        self,
        api_client: AsyncClient,
        two_agents: tuple[str, str],
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
    ) -> None:
        _, run_id = await published_run(api_client, "exit-flow", self.definition(*two_agents))
        await drain(session_factory, integration_settings, uuid.UUID(run_id))

        async with session_factory() as session:
            result = await session.execute(
                select(ChannelOutput).where(ChannelOutput.run_id == uuid.UUID(run_id))
            )
            outputs = list(result.scalars().all())
            writers = await session.execute(
                select(RunNode)
                .where(RunNode.run_id == uuid.UUID(run_id), RunNode.node_key == "writer")
                .order_by(RunNode.iteration)
            )
            drafts = list(writers.scalars().all())

        assert len(outputs) == 1
        assert drafts[1].output_json["data"]["decision"] == "approve"
