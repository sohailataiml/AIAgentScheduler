"""ARQ job functions.

Job payloads stay small and reference durable identifiers only. The database
row, never the Redis job id, decides whether work has already happened.
"""

from __future__ import annotations

from yuno.workers.jobs.channels import (
    recover_channel_output_leases,
    send_channel_output,
    signal_channel_activity,
    sweep_due_channel_outputs,
)
from yuno.workers.jobs.delivery import (
    deliver_message,
    recover_delivery_leases,
    sweep_due_deliveries,
)
from yuno.workers.jobs.execution import execute_run_node
from yuno.workers.jobs.maintenance import report_queue_depth
from yuno.workers.jobs.memory import summarise_conversations
from yuno.workers.jobs.recovery import (
    enforce_run_deadlines,
    recover_expired_leases,
    recover_unenqueued_work,
    requeue_due_retries,
)
from yuno.workers.jobs.scheduling import (
    fire_schedule_occurrence,
    plan_schedules,
    recover_occurrence_leases,
    sweep_due_occurrences,
)

JOB_FUNCTIONS = [
    execute_run_node,
    deliver_message,
    fire_schedule_occurrence,
    send_channel_output,
    signal_channel_activity,
]
"""Consumed by the worker process."""

CRON_FUNCTIONS = [
    report_queue_depth,
    recover_expired_leases,
    recover_unenqueued_work,
    requeue_due_retries,
    enforce_run_deadlines,
    plan_schedules,
    sweep_due_occurrences,
    recover_occurrence_leases,
    sweep_due_deliveries,
    recover_delivery_leases,
    sweep_due_channel_outputs,
    recover_channel_output_leases,
    summarise_conversations,
]
"""Run by the scheduler process only."""

__all__ = [
    "CRON_FUNCTIONS",
    "JOB_FUNCTIONS",
    "deliver_message",
    "enforce_run_deadlines",
    "execute_run_node",
    "fire_schedule_occurrence",
    "plan_schedules",
    "recover_channel_output_leases",
    "recover_delivery_leases",
    "recover_expired_leases",
    "recover_occurrence_leases",
    "recover_unenqueued_work",
    "report_queue_depth",
    "requeue_due_retries",
    "send_channel_output",
    "signal_channel_activity",
    "summarise_conversations",
    "sweep_due_channel_outputs",
    "sweep_due_deliveries",
    "sweep_due_occurrences",
]
