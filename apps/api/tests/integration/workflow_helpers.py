"""Helpers for building, publishing, and draining workflow runs in tests."""

from __future__ import annotations

import uuid
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.core.config import Settings
from yuno.db.models.run import RunNode
from yuno.domain.enums import RunNodeStatus
from yuno.runtimes.fake import FakeRuntimeAdapter
from yuno.services.execution import ExecutionService

MAX_DRAIN_STEPS = 60


async def create_agent(client: AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/api/v1/agents", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def create_workflow(
    client: AsyncClient, slug: str, definition: dict[str, Any]
) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/workflows",
        json={"slug": slug, "name": slug.replace("-", " ").title(), "definition": definition},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def publish(client: AsyncClient, workflow_id: str) -> dict[str, Any]:
    response = await client.post(f"/api/v1/workflows/{workflow_id}/publish", json={})
    assert response.status_code == 200, response.text
    return response.json()


async def start_run(
    client: AsyncClient,
    workflow_id: str,
    text: str = "Explain why durable queues matter",
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    response = await client.post(
        f"/api/v1/workflows/{workflow_id}/runs",
        json={"input": text},
        headers=headers or {},
    )
    assert response.status_code == 202, response.text
    return response.json()


def executor(settings: Settings) -> ExecutionService:
    return ExecutionService(settings, FakeRuntimeAdapter())


async def pending_node_ids(session: AsyncSession, run_id: uuid.UUID) -> list[uuid.UUID]:
    """Node executions waiting to run, oldest first."""
    result = await session.execute(
        select(RunNode.id)
        .where(
            RunNode.run_id == run_id,
            RunNode.status.in_([RunNodeStatus.QUEUED.value, RunNodeStatus.PENDING.value]),
        )
        .order_by(RunNode.created_at, RunNode.id)
    )
    return list(result.scalars().all())


async def drain(
    session_factory: Any,
    settings: Settings,
    run_id: uuid.UUID,
    *,
    max_steps: int = MAX_DRAIN_STEPS,
) -> list[str]:
    """Execute queued nodes until the run settles.

    Stands in for the ARQ worker loop: the engine decides what becomes ready,
    this just keeps pulling whatever is queued. Returns the outcome of each step
    so a test can assert on the sequence.
    """
    outcomes: list[str] = []
    service = executor(settings)

    for _ in range(max_steps):
        async with session_factory() as session:
            ready = await pending_node_ids(session, run_id)
        if not ready:
            return outcomes
        for node_id in ready:
            outcomes.append(await service.execute(node_id))

    raise AssertionError(f"run {run_id} did not settle within {max_steps} steps")


async def node_history(session: AsyncSession, run_id: uuid.UUID) -> list[tuple[str, int, str]]:
    """`(node_key, iteration, status)` for every execution, in creation order."""
    result = await session.execute(
        select(RunNode.node_key, RunNode.iteration, RunNode.status)
        .where(RunNode.run_id == run_id)
        .order_by(RunNode.created_at, RunNode.id)
    )
    return [(row.node_key, row.iteration, row.status) for row in result]


__all__ = [
    "MAX_DRAIN_STEPS",
    "create_agent",
    "create_workflow",
    "drain",
    "executor",
    "node_history",
    "pending_node_ids",
    "publish",
    "start_run",
]
