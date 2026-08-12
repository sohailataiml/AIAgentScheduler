"""Node execution job.

The payload is one durable identifier. Everything else is read from PostgreSQL,
so a job that is delivered twice, delivered late, or replayed after a restart
converges on the same durable outcome.
"""

from __future__ import annotations

import uuid

from yuno.core.logging import get_logger
from yuno.runtimes.registry import get_runtime
from yuno.services.execution import ExecutionService
from yuno.workers.context import JobContext, settings_from

logger = get_logger("yuno.worker.execution")


async def execute_run_node(ctx: JobContext, run_node_id: str) -> str:
    """Execute one run node. Returns the outcome for logs and tests."""
    settings = settings_from(ctx)
    node_id = uuid.UUID(run_node_id)

    service = ExecutionService(settings, get_runtime(settings))
    outcome = await service.execute(node_id)

    logger.info("job.execute_run_node", run_node_id=run_node_id, outcome=outcome)
    return outcome


__all__ = ["execute_run_node"]
