"""Redis access.

Redis is used for ARQ queues, short-lived locks, rate counters, and SSE wake-up
notifications only. Nothing here is a system of record: every value stored in
Redis can be deleted without losing durable business state.
"""

from __future__ import annotations

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from redis.asyncio import Redis

from yuno.core.config import Settings, get_settings
from yuno.workers.queues import JOBS_QUEUE

_arq_pool: ArqRedis | None = None
_redis: Redis | None = None


def redis_settings(settings: Settings | None = None) -> RedisSettings:
    return RedisSettings.from_dsn((settings or get_settings()).redis_url)


async def get_arq_pool() -> ArqRedis:
    """Shared enqueue-side pool, bound to the work queue.

    Cron occurrences live on a separate queue (see `yuno.workers.queues`), so
    everything enqueued through this pool is work a worker can execute.
    """
    global _arq_pool
    if _arq_pool is None:
        _arq_pool = await create_pool(redis_settings(), default_queue_name=JOBS_QUEUE)
    return _arq_pool


def set_arq_pool(pool: ArqRedis | None) -> None:
    """Override the process pool (used by tests and worker startup)."""
    global _arq_pool
    _arq_pool = pool


def get_redis() -> Redis:
    """Plain Redis client for pub/sub, locks, and health checks."""
    global _redis
    if _redis is None:
        _redis = Redis.from_url(get_settings().redis_url, decode_responses=True)
    return _redis


async def close_redis() -> None:
    global _arq_pool, _redis
    if _arq_pool is not None:
        await _arq_pool.aclose()
        _arq_pool = None
    if _redis is not None:
        await _redis.aclose()
        _redis = None


__all__ = [
    "ArqRedis",
    "close_redis",
    "get_arq_pool",
    "get_redis",
    "redis_settings",
    "set_arq_pool",
]
