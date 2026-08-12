"""ARQ entry points.

Two roles share one image:

* `arq yuno.workers.main.WorkerSettings`    - executes queued work
* `arq yuno.workers.main.SchedulerSettings` - runs cron tasks (sweeps, schedules)

Keeping cron in a separate process on its own queue means scaling workers never
multiplies scheduled fires, and a worker never pops a cron job it cannot run.
"""

from __future__ import annotations

from typing import Any, ClassVar

from arq import cron
from arq.connections import RedisSettings

from yuno.core.config import get_settings
from yuno.core.redis import redis_settings
from yuno.workers.context import JobContext, on_shutdown, on_startup
from yuno.workers.jobs import (
    JOB_FUNCTIONS,
    enforce_run_deadlines,
    plan_schedules,
    recover_channel_output_leases,
    recover_delivery_leases,
    recover_expired_leases,
    recover_occurrence_leases,
    recover_unenqueued_work,
    report_queue_depth,
    requeue_due_retries,
    summarise_conversations,
    sweep_due_channel_outputs,
    sweep_due_deliveries,
    sweep_due_occurrences,
)
from yuno.workers.queues import CRON_QUEUE, HEALTH_CHECK_INTERVAL_SECONDS, JOBS_QUEUE


async def _worker_startup(ctx: JobContext) -> None:
    await on_startup(ctx, service_name="yuno-worker")


async def _scheduler_startup(ctx: JobContext) -> None:
    await on_startup(ctx, service_name="yuno-scheduler")


# ARQ reads `redis_settings` as a plain attribute, so it is resolved when the
# worker module is imported - after the environment has been populated.
_REDIS_SETTINGS: RedisSettings = redis_settings(get_settings())


class WorkerSettings:
    """Executes queued jobs. Retries are ARQ-level; business attempts live in PostgreSQL."""

    functions = JOB_FUNCTIONS
    queue_name = JOBS_QUEUE
    redis_settings = _REDIS_SETTINGS
    on_startup = staticmethod(_worker_startup)
    on_shutdown = staticmethod(on_shutdown)
    max_jobs = 10
    job_timeout = 600
    keep_result = 3600
    # One ARQ attempt per delivery: retry policy is owned by the durable node
    # state machine, which persists attempts and the next availability.
    max_tries = 1
    # ARQ writes a health key with a TTL of interval + 1 second. The default is
    # an hour, which would make a dead worker look alive on the operations
    # dashboard for most of a working day; this makes the key mean "alive within
    # the last quarter minute".
    health_check_interval = HEALTH_CHECK_INTERVAL_SECONDS


class SchedulerSettings:
    """Runs cron tasks only; it does not consume the work queue."""

    functions: ClassVar[list[Any]] = []
    cron_jobs: ClassVar[list[Any]] = [
        cron(report_queue_depth, second=0, run_at_startup=True, unique=True),
        cron(recover_expired_leases, second=15, unique=True),
        cron(requeue_due_retries, second=30, unique=True),
        cron(recover_unenqueued_work, minute=set(range(0, 60, 2)), second=45, unique=True),
        cron(enforce_run_deadlines, second=10, unique=True),
        # Planning runs four times a minute so a schedule fires within seconds
        # of its instant. Replanning the same window writes nothing, so a
        # frequent pass costs a query rather than duplicate firings.
        cron(plan_schedules, second={0, 15, 30, 45}, run_at_startup=True, unique=True),
        # The same cadence as planning, and for the same reason. Planning looks
        # ahead, so an occurrence it created is usually *not* due yet and is
        # enqueued by this sweep when its instant arrives - which makes the
        # sweep the primary path for anything faster than one firing a minute,
        # not merely a safety net.
        cron(sweep_due_occurrences, second={5, 20, 35, 50}, unique=True),
        cron(recover_occurrence_leases, second=35, unique=True),
        cron(sweep_due_deliveries, second={5, 25, 45}, unique=True),
        cron(recover_delivery_leases, second=40, unique=True),
        # A person is waiting at the other end of a channel reply, so this
        # sweeps on the same cadence as agent-to-agent delivery rather than the
        # slower recovery tempo the lease reclaim uses.
        cron(sweep_due_channel_outputs, second={10, 30, 50}, unique=True),
        cron(recover_channel_output_leases, second=45, unique=True),
        cron(summarise_conversations, minute=set(range(0, 60, 5)), second=50, unique=True),
    ]
    queue_name = CRON_QUEUE
    redis_settings = _REDIS_SETTINGS
    on_startup = staticmethod(_scheduler_startup)
    on_shutdown = staticmethod(on_shutdown)
    max_jobs = 4
    job_timeout = 120
    health_check_interval = HEALTH_CHECK_INTERVAL_SECONDS


__all__ = ["SchedulerSettings", "WorkerSettings"]
