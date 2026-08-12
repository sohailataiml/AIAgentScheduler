"""Canonical string enums.

These values are persisted verbatim and appear in API payloads and events, so
they are part of the public contract. Adding a value requires a migration that
widens the matching CHECK constraint.
"""

from __future__ import annotations

from enum import StrEnum


class AgentStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"
    ARCHIVED = "archived"


class RuntimeType(StrEnum):
    OPENCLAW = "openclaw"


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"

    @property
    def is_terminal(self) -> bool:
        return self in _TERMINAL_RUN_STATUSES


class RunNodeStatus(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    RETRY_WAIT = "retry_wait"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"

    @property
    def is_terminal(self) -> bool:
        return self in _TERMINAL_NODE_STATUSES


class TriggerType(StrEnum):
    AGENT_TEST = "agent_test"
    MANUAL = "manual"
    UI = "ui"
    TELEGRAM = "telegram"
    SCHEDULE = "schedule"
    MESSAGE = "message"
    """A run started because another agent sent this one a durable message."""


class NodeType(StrEnum):
    TRIGGER = "trigger"
    AGENT = "agent"
    ROUTER = "router"
    MERGE = "merge"
    TELEGRAM_OUTPUT = "telegram_output"
    END = "end"


class MemoryScope(StrEnum):
    AGENT = "agent"
    CONVERSATION = "conversation"
    WORKFLOW = "workflow"


class MemoryKind(StrEnum):
    FACT = "fact"
    SUMMARY = "summary"
    INSTRUCTION = "instruction"
    WORKING = "working"
    """Short-lived scratch state for one conversation or run."""


class MemorySource(StrEnum):
    """Where a memory came from. Provenance is never inferred later."""

    OPERATOR = "operator"
    RUNTIME = "runtime"
    SUMMARIZER = "summarizer"


class MisfirePolicy(StrEnum):
    FIRE_ONCE = "fire_once"
    SKIP = "skip"


class WorkflowStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class WorkflowVersionStatus(StrEnum):
    PUBLISHED = "published"
    SUPERSEDED = "superseded"


class EdgeResolution(StrEnum):
    """Whether a branch fired or was eliminated as a dead path.

    A merge is ready once every inbound edge has resolved either way, which is
    what lets a router skip one branch without stalling the join forever.
    """

    TAKEN = "taken"
    SKIPPED = "skipped"


class ChannelKind(StrEnum):
    """External channels the platform can talk to. Telegram is the only one in
    V1; the adapter port exists so a second one is an addition, not a rewrite."""

    TELEGRAM = "telegram"


class ChannelStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class ChannelMode(StrEnum):
    """How inbound updates arrive.

    Telegram refuses `getUpdates` while a webhook is registered, so these are
    genuinely exclusive and the connection records which one is in force.
    """

    WEBHOOK = "webhook"
    POLLING = "polling"


class ChannelUpdateStatus(StrEnum):
    """What the platform did with one inbound update.

    Every update is recorded, including the ones that were refused, so an
    operator can tell "nothing arrived" apart from "it arrived and was
    rejected".
    """

    ACCEPTED = "accepted"
    IGNORED = "ignored"
    REJECTED = "rejected"


class ChannelOutputStatus(StrEnum):
    """Lifecycle of one outbound channel message.

    `pending -> leased -> sent`, or `-> retry_wait -> pending`, or
    `-> dead_letter` once attempts are exhausted. `failed` predates the
    delivery worker and is retained so historical rows stay readable.
    """

    PENDING = "pending"
    LEASED = "leased"
    RETRY_WAIT = "retry_wait"
    SENT = "sent"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"

    @property
    def is_terminal(self) -> bool:
        return self in {
            ChannelOutputStatus.SENT,
            ChannelOutputStatus.FAILED,
            ChannelOutputStatus.DEAD_LETTER,
        }


class MessageKind(StrEnum):
    """What one agent is asking another to do with a message."""

    TASK = "task"
    RESULT = "result"
    REVISION = "revision"
    NOTICE = "notice"


class MessageStatus(StrEnum):
    """Lifecycle of the durable message itself, not of one delivery attempt."""

    PENDING = "pending"
    DELIVERED = "delivered"
    DEAD_LETTER = "dead_letter"
    CANCELLED = "cancelled"


class OutboxStatus(StrEnum):
    """Lifecycle of one outbox entry.

    `pending -> leased -> delivered`, or `pending -> leased -> retry_wait ->
    pending`, or `-> dead_letter` once attempts are exhausted.
    """

    PENDING = "pending"
    LEASED = "leased"
    RETRY_WAIT = "retry_wait"
    DELIVERED = "delivered"
    DEAD_LETTER = "dead_letter"

    @property
    def is_terminal(self) -> bool:
        return self in {OutboxStatus.DELIVERED, OutboxStatus.DEAD_LETTER}


class ScheduleKind(StrEnum):
    CRON = "cron"
    INTERVAL = "interval"
    ONE_SHOT = "one_shot"


class OccurrenceStatus(StrEnum):
    """One scheduled firing. Uniqueness on `(schedule, scheduled_for)` is what
    makes a restart unable to fire the same occurrence twice."""

    PENDING = "pending"
    LEASED = "leased"
    STARTED = "started"
    SKIPPED = "skipped"
    FAILED = "failed"

    @property
    def is_terminal(self) -> bool:
        return self in {
            OccurrenceStatus.STARTED,
            OccurrenceStatus.SKIPPED,
            OccurrenceStatus.FAILED,
        }


class GuardrailStage(StrEnum):
    """The four points where policy is enforced around the runtime."""

    INGRESS = "ingress"
    PRE_RUNTIME = "pre_runtime"
    TOOL_REQUEST = "tool_request"
    MESSAGE_REQUEST = "message_request"
    EGRESS = "egress"


class GuardrailDecision(StrEnum):
    ALLOW = "allow"
    BLOCK = "block"
    REDACT = "redact"
    REQUIRE_APPROVAL = "require_approval"

    @property
    def is_denial(self) -> bool:
        return self in {GuardrailDecision.BLOCK, GuardrailDecision.REQUIRE_APPROVAL}


_TERMINAL_RUN_STATUSES = frozenset(
    {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.TIMED_OUT}
)

_TERMINAL_NODE_STATUSES = frozenset(
    {
        RunNodeStatus.SUCCEEDED,
        RunNodeStatus.FAILED,
        RunNodeStatus.CANCELLED,
        RunNodeStatus.TIMED_OUT,
    }
)


def values(enum_cls: type[StrEnum]) -> list[str]:
    """String values of an enum, for CHECK constraints and JSON schemas."""
    return [member.value for member in enum_cls]


__all__ = [
    "AgentStatus",
    "ChannelKind",
    "ChannelMode",
    "ChannelOutputStatus",
    "ChannelStatus",
    "ChannelUpdateStatus",
    "EdgeResolution",
    "GuardrailDecision",
    "GuardrailStage",
    "MemoryKind",
    "MemoryScope",
    "MemorySource",
    "MessageKind",
    "MessageStatus",
    "MisfirePolicy",
    "NodeType",
    "OccurrenceStatus",
    "OutboxStatus",
    "RunNodeStatus",
    "RunStatus",
    "RuntimeType",
    "ScheduleKind",
    "TriggerType",
    "WorkflowStatus",
    "WorkflowVersionStatus",
    "values",
]
