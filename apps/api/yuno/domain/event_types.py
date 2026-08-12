"""Durable event type names.

Every UI-relevant state transition appends one of these to the `events` table in
the same transaction as the state it describes. SSE frames use the event row's
`sequence` as the frame id, so a reconnecting client replays from PostgreSQL.

Payloads never contain secrets, authorization headers, or unredacted sensitive
values.
"""

from __future__ import annotations

from typing import Final

RUN_CREATED: Final = "run.created"
RUN_STARTED: Final = "run.started"
RUN_SUCCEEDED: Final = "run.succeeded"
RUN_FAILED: Final = "run.failed"
RUN_CANCELLED: Final = "run.cancelled"
RUN_TIMED_OUT: Final = "run.timed_out"

NODE_QUEUED: Final = "node.queued"
NODE_STARTED: Final = "node.started"
NODE_SUCCEEDED: Final = "node.succeeded"
NODE_FAILED: Final = "node.failed"
NODE_RETRY_SCHEDULED: Final = "node.retry_scheduled"
NODE_CANCELLED: Final = "node.cancelled"

NODE_TIMED_OUT: Final = "node.timed_out"

EDGE_TAKEN: Final = "edge.taken"
EDGE_SKIPPED: Final = "edge.skipped"
LOOP_ITERATION: Final = "loop.iteration"

RUNTIME_DELTA: Final = "runtime.delta"
RUNTIME_USAGE: Final = "runtime.usage"
RUNTIME_STARTED: Final = "runtime.started"
RUNTIME_COMPLETED: Final = "runtime.completed"
RUNTIME_FAILED: Final = "runtime.failed"
WORKSPACE_COMPILED: Final = "workspace.compiled"
MEMORY_COMPILED: Final = "memory.compiled"

CHANNEL_OUTPUT_RECORDED: Final = "channel.output_recorded"
CHANNEL_MESSAGE_RECEIVED: Final = "channel.message_received"
CHANNEL_MESSAGE_REJECTED: Final = "channel.message_rejected"
CHANNEL_MESSAGE_DUPLICATE: Final = "channel.message_duplicate"
CHANNEL_OUTPUT_SENT: Final = "channel.output_sent"
CHANNEL_OUTPUT_FAILED: Final = "channel.output_failed"
CHANNEL_OUTPUT_DEAD_LETTERED: Final = "channel.output_dead_lettered"
CHANNEL_OUTPUT_REPLAYED: Final = "channel.output_replayed"
CHANNEL_CONNECTED: Final = "channel.connected"
CHANNEL_UPDATED: Final = "channel.updated"

TOOL_REQUESTED: Final = "tool.requested"
TOOL_RESULT: Final = "tool.result"

MESSAGE_REQUESTED: Final = "message.requested"
MESSAGE_ENQUEUED: Final = "message.enqueued"
MESSAGE_DELIVERED: Final = "message.delivered"
MESSAGE_DELIVERY_FAILED: Final = "message.delivery_failed"
MESSAGE_DEAD_LETTERED: Final = "message.dead_lettered"
MESSAGE_REPLAYED: Final = "message.replayed"

MEMORY_WRITTEN: Final = "memory.written"
MEMORY_SUMMARISED: Final = "memory.summarised"

SCHEDULE_FIRED: Final = "schedule.fired"
SCHEDULE_SKIPPED: Final = "schedule.skipped"
SCHEDULE_FAILED: Final = "schedule.failed"

GUARDRAIL_BLOCKED: Final = "guardrail.blocked"
GUARDRAIL_REDACTED: Final = "guardrail.redacted"

ALL_EVENT_TYPES: Final = frozenset(
    {
        RUN_CREATED,
        RUN_STARTED,
        RUN_SUCCEEDED,
        RUN_FAILED,
        RUN_CANCELLED,
        RUN_TIMED_OUT,
        NODE_QUEUED,
        NODE_STARTED,
        NODE_SUCCEEDED,
        NODE_FAILED,
        NODE_RETRY_SCHEDULED,
        NODE_CANCELLED,
        NODE_TIMED_OUT,
        EDGE_TAKEN,
        EDGE_SKIPPED,
        LOOP_ITERATION,
        RUNTIME_DELTA,
        RUNTIME_USAGE,
        RUNTIME_STARTED,
        RUNTIME_COMPLETED,
        RUNTIME_FAILED,
        WORKSPACE_COMPILED,
        MEMORY_COMPILED,
        TOOL_REQUESTED,
        TOOL_RESULT,
        MESSAGE_REQUESTED,
        MESSAGE_ENQUEUED,
        MESSAGE_DELIVERED,
        MESSAGE_DELIVERY_FAILED,
        MESSAGE_DEAD_LETTERED,
        MESSAGE_REPLAYED,
        MEMORY_WRITTEN,
        MEMORY_SUMMARISED,
        SCHEDULE_FIRED,
        SCHEDULE_SKIPPED,
        SCHEDULE_FAILED,
        GUARDRAIL_BLOCKED,
        GUARDRAIL_REDACTED,
        CHANNEL_OUTPUT_RECORDED,
        CHANNEL_MESSAGE_RECEIVED,
        CHANNEL_MESSAGE_REJECTED,
        CHANNEL_MESSAGE_DUPLICATE,
        CHANNEL_OUTPUT_SENT,
        CHANNEL_OUTPUT_FAILED,
        CHANNEL_OUTPUT_DEAD_LETTERED,
        CHANNEL_OUTPUT_REPLAYED,
        CHANNEL_CONNECTED,
        CHANNEL_UPDATED,
    }
)

TERMINAL_RUN_EVENTS: Final = frozenset({RUN_SUCCEEDED, RUN_FAILED, RUN_CANCELLED, RUN_TIMED_OUT})


__all__ = [
    "ALL_EVENT_TYPES",
    "CHANNEL_CONNECTED",
    "CHANNEL_MESSAGE_DUPLICATE",
    "CHANNEL_MESSAGE_RECEIVED",
    "CHANNEL_MESSAGE_REJECTED",
    "CHANNEL_OUTPUT_DEAD_LETTERED",
    "CHANNEL_OUTPUT_FAILED",
    "CHANNEL_OUTPUT_RECORDED",
    "CHANNEL_OUTPUT_REPLAYED",
    "CHANNEL_OUTPUT_SENT",
    "CHANNEL_UPDATED",
    "EDGE_SKIPPED",
    "EDGE_TAKEN",
    "GUARDRAIL_BLOCKED",
    "GUARDRAIL_REDACTED",
    "LOOP_ITERATION",
    "MEMORY_COMPILED",
    "MEMORY_SUMMARISED",
    "MEMORY_WRITTEN",
    "MESSAGE_DEAD_LETTERED",
    "MESSAGE_DELIVERED",
    "MESSAGE_DELIVERY_FAILED",
    "MESSAGE_ENQUEUED",
    "MESSAGE_REPLAYED",
    "MESSAGE_REQUESTED",
    "NODE_CANCELLED",
    "NODE_FAILED",
    "NODE_QUEUED",
    "NODE_RETRY_SCHEDULED",
    "NODE_STARTED",
    "NODE_SUCCEEDED",
    "NODE_TIMED_OUT",
    "RUNTIME_COMPLETED",
    "RUNTIME_DELTA",
    "RUNTIME_FAILED",
    "RUNTIME_STARTED",
    "RUNTIME_USAGE",
    "RUN_CANCELLED",
    "RUN_CREATED",
    "RUN_FAILED",
    "RUN_STARTED",
    "RUN_SUCCEEDED",
    "RUN_TIMED_OUT",
    "SCHEDULE_FAILED",
    "SCHEDULE_FIRED",
    "SCHEDULE_SKIPPED",
    "TERMINAL_RUN_EVENTS",
    "TOOL_REQUESTED",
    "TOOL_RESULT",
    "WORKSPACE_COMPILED",
]
