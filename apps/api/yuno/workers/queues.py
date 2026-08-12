"""Queue names.

Work and cron live on separate Redis queues. ARQ pushes cron occurrences onto
the queue its scheduler owns, and a worker that does not declare those cron jobs
would pop them and fail with "function not found". Splitting the queues keeps
each process consuming only work it can execute, and lets workers scale without
multiplying scheduled fires.
"""

from __future__ import annotations

JOBS_QUEUE = "yuno:jobs"
"""Durable work enqueued by the API and by other jobs."""

CRON_QUEUE = "yuno:cron"
"""Scheduler-only queue for cron occurrences."""

HEALTH_CHECK_INTERVAL_SECONDS = 15
"""How often a worker refreshes its liveness key.

ARQ gives that key a TTL of this plus one second, so its presence answers "was
this process alive a moment ago" rather than "was it alive at some point today".
The default is an hour, which would let the operations dashboard show a dead
worker as healthy for most of a working day."""

HEALTH_CHECK_KEY_SUFFIX = ":health-check"
"""ARQ's own suffix. Mirrored here so the API can read worker liveness without
importing the worker package."""


def health_check_key(queue_name: str) -> str:
    return f"{queue_name}{HEALTH_CHECK_KEY_SUFFIX}"


__all__ = [
    "CRON_QUEUE",
    "HEALTH_CHECK_INTERVAL_SECONDS",
    "HEALTH_CHECK_KEY_SUFFIX",
    "JOBS_QUEUE",
    "health_check_key",
]
