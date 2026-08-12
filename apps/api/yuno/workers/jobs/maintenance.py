"""Maintenance jobs that keep operational signals fresh."""

from __future__ import annotations

import time

from yuno.core.logging import get_logger
from yuno.core.redis import get_arq_pool
from yuno.observability.metrics import QUEUE_DEPTH, QUEUE_OLDEST_JOB_AGE
from yuno.workers.context import JobContext
from yuno.workers.queues import JOBS_QUEUE

logger = get_logger("yuno.worker.maintenance")


async def report_queue_depth(ctx: JobContext) -> dict[str, float]:
    """Publish queue depth and oldest-job age.

    ARQ stores queued jobs in a sorted set scored by their earliest run time in
    milliseconds, so the lowest score is the oldest ready job.
    """
    del ctx
    pool = await get_arq_pool()
    queue = JOBS_QUEUE

    depth = await pool.zcard(queue)
    oldest = await pool.zrange(queue, 0, 0, withscores=True)

    age_seconds = 0.0
    if oldest:
        _member, score = oldest[0]
        age_seconds = max(0.0, time.time() - float(score) / 1000.0)

    QUEUE_DEPTH.labels(queue).set(depth)
    QUEUE_OLDEST_JOB_AGE.labels(queue).set(age_seconds)
    logger.debug("worker.queue_depth", queue=queue, depth=depth, oldest_age_s=age_seconds)
    return {"depth": float(depth), "oldest_age_seconds": age_seconds}


__all__ = ["report_queue_depth"]
