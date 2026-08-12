"""The `AgentRuntime` port.

This module is the entire contract between Yuno's orchestration layer and
whichever engine actually executes an agent turn. Adapters translate their own
protocol into these types and raise only the four runtime errors declared in
`yuno.core.errors`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

# --- Request side ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ModelSettings:
    model: str
    temperature: float = 0.2
    max_output_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool the agent is allowed to call during this turn.

    The list is already filtered by the guardrail pipeline; the runtime must not
    widen it.
    """

    name: str
    description: str = ""
    parameters_schema: dict[str, Any] = field(default_factory=dict)


MemoryKindLiteral = Literal["fact", "summary", "instruction", "working"]


@dataclass(frozen=True, slots=True)
class MemoryItem:
    """One selected memory. Provenance stays with the item for auditability."""

    id: str
    kind: MemoryKindLiteral
    content: str
    importance: int = 0
    pinned: bool = False
    """Operator-pinned. Compilers order these first and never truncate them."""


@dataclass(frozen=True, slots=True)
class HistoryMessage:
    role: Literal["user", "agent", "system"]
    content: str
    author: str | None = None


@dataclass(frozen=True, slots=True)
class TraceContext:
    """W3C trace context propagated from HTTP through jobs into the runtime."""

    correlation_id: str
    traceparent: str | None = None
    tracestate: str | None = None


@dataclass(frozen=True, slots=True)
class GuardrailLimits:
    """The guardrail settings a runtime is allowed to know about.

    A flattened, dependency-free view of the agent's guardrail policy. The port
    stays free of pydantic and of `yuno.domain`, so an adapter can be written
    against it without importing half the platform - and so a runtime can never
    reach the policy object it might be tempted to widen.
    """

    max_output_chars: int = 20_000
    max_tool_calls: int = 4
    redact_secrets: bool = True


@dataclass(frozen=True, slots=True)
class ScheduleContext:
    """Present when this turn was started by a schedule rather than a person."""

    schedule_id: str
    scheduled_for: datetime
    kind: str = "cron"


@dataclass(frozen=True, slots=True)
class CostBudget:
    """What this turn may spend.

    Enforced by the platform. An adapter passes what the provider understands
    and reports the rest back as usage; it never decides the ceiling itself.
    """

    max_output_tokens: int | None = None
    max_seconds: int | None = None
    max_tool_calls: int = 4


@dataclass(frozen=True, slots=True)
class TurnRequest:
    """Everything a runtime needs for exactly one agent turn.

    Immutable, and the only object that crosses the runtime port. `RuntimeContext`
    is the canonical name for it; `TurnRequest` remains as an alias so nothing
    written against the M1 port had to change.

    `execution_id` is stable across retries of the same node execution so an
    adapter can deduplicate and Yuno can ignore late completions.
    """

    execution_id: str
    agent_id: str
    agent_slug: str
    agent_name: str
    persona_prompt: str
    model: ModelSettings
    input_text: str
    deadline_at: datetime
    trace: TraceContext
    input_data: dict[str, Any] = field(default_factory=dict)
    memories: tuple[MemoryItem, ...] = ()
    tools: tuple[ToolSpec, ...] = ()
    history: tuple[HistoryMessage, ...] = ()
    workspace_id: str | None = None

    # --- added at M4, all defaulted so the M1 port stays source-compatible ---
    run_id: str = ""
    workflow_id: str | None = None
    node_key: str = ""
    conversation_id: str = ""
    """Empty when this turn is not part of a conversation."""
    guardrails: GuardrailLimits = field(default_factory=GuardrailLimits)
    budget: CostBudget = field(default_factory=CostBudget)
    schedule: ScheduleContext | None = None
    metadata: Mapping[str, str] = field(default_factory=dict)
    """Execution metadata for tracing and provider passthrough. Never secrets."""

    @property
    def pinned_memories(self) -> tuple[MemoryItem, ...]:
        """Operator-pinned memories, which must survive any truncation."""
        return tuple(item for item in self.memories if item.pinned)

    @property
    def summaries(self) -> tuple[MemoryItem, ...]:
        return tuple(item for item in self.memories if item.kind == "summary" and not item.pinned)

    @property
    def facts(self) -> tuple[MemoryItem, ...]:
        return tuple(
            item
            for item in self.memories
            if item.kind in ("fact", "instruction") and not item.pinned
        )

    @property
    def working_memories(self) -> tuple[MemoryItem, ...]:
        """Recent conversation turns, oldest first, as the platform selected them."""
        return tuple(item for item in self.memories if item.kind == "working" and not item.pinned)


RuntimeContext = TurnRequest
"""Canonical name for the immutable per-turn input. See ADR 0001, Decision 2."""


# --- Response side --------------------------------------------------------

RuntimeEventType = Literal[
    "started",
    "diagnostic",
    "text_delta",
    "tool_requested",
    "tool_result",
    "message_requested",
    "usage",
    "completed",
    "failed",
]


@dataclass(frozen=True, slots=True)
class RuntimeStarted:
    execution_id: str
    type: Literal["started"] = "started"


@dataclass(frozen=True, slots=True)
class RuntimeTextDelta:
    execution_id: str
    text: str
    type: Literal["text_delta"] = "text_delta"


@dataclass(frozen=True, slots=True)
class RuntimeToolRequested:
    execution_id: str
    call_id: str
    tool_name: str
    arguments: dict[str, Any]
    type: Literal["tool_requested"] = "tool_requested"


@dataclass(frozen=True, slots=True)
class RuntimeToolResult:
    execution_id: str
    call_id: str
    tool_name: str
    ok: bool
    result: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    type: Literal["tool_result"] = "tool_result"


@dataclass(frozen=True, slots=True)
class RuntimeMessageRequested:
    """The agent asked to send a durable message to another agent.

    Yuno validates the recipient and guardrails before anything is persisted;
    the runtime never delivers messages itself.
    """

    execution_id: str
    recipient_slug: str
    subject: str
    content: dict[str, Any]
    kind: str = "task"
    type: Literal["message_requested"] = "message_requested"


@dataclass(frozen=True, slots=True)
class RuntimeMemoryWrite:
    """A memory the agent asked to persist. Subject to guardrails."""

    scope: Literal["agent", "conversation", "workflow"]
    kind: Literal["fact", "summary", "instruction", "working"]
    content: str
    importance: int = 0


@dataclass(frozen=True, slots=True)
class RuntimeDiagnostic:
    """Something an adapter did that an operator should be able to see.

    Deliberately generic: the name is a platform event type, and the detail is a
    small JSON-safe dictionary. That lets an adapter surface its own preparation
    steps - compiling a workspace, compiling memory - without the port learning
    what a workspace is, and without any adapter being able to invent an event
    type the platform does not already know.
    """

    execution_id: str
    name: str
    detail: dict[str, Any] = field(default_factory=dict)
    type: Literal["diagnostic"] = "diagnostic"


@dataclass(frozen=True, slots=True)
class RuntimeUsage:
    execution_id: str
    input_tokens: int = 0
    output_tokens: int = 0
    type: Literal["usage"] = "usage"


@dataclass(frozen=True, slots=True)
class RuntimeCompleted:
    execution_id: str
    output_text: str
    output_data: dict[str, Any] = field(default_factory=dict)
    memory_writes: tuple[RuntimeMemoryWrite, ...] = ()
    type: Literal["completed"] = "completed"


@dataclass(frozen=True, slots=True)
class RuntimeFailed:
    execution_id: str
    code: str
    message: str
    retryable: bool = False
    type: Literal["failed"] = "failed"


RuntimeEvent = (
    RuntimeStarted
    | RuntimeDiagnostic
    | RuntimeTextDelta
    | RuntimeToolRequested
    | RuntimeToolResult
    | RuntimeMessageRequested
    | RuntimeUsage
    | RuntimeCompleted
    | RuntimeFailed
)


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    """One completed tool call, as it appeared to the platform."""

    call_id: str
    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    ok: bool = True
    result: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    duration_ms: int = 0


@dataclass(frozen=True, slots=True)
class RuntimeUsageTotals:
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def reported(self) -> bool:
        """Whether the provider reported anything at all.

        Zero tokens means "not reported" rather than "no work done": this build
        only populates `usage` when the provider does.
        """
        return bool(self.input_tokens or self.output_tokens)


@dataclass(frozen=True, slots=True)
class RuntimeResult:
    """What one finished turn produced.

    The aggregate an event stream folds down to. Nothing here is persisted by a
    runtime: the workflow engine already owns persistence, and an adapter that
    wrote to the database would be doing the platform's job.
    """

    output_text: str = ""
    output_data: dict[str, Any] = field(default_factory=dict)
    tool_calls: tuple[ToolCallRecord, ...] = ()
    usage: RuntimeUsageTotals = field(default_factory=RuntimeUsageTotals)
    latency_ms: int = 0
    provider: str = ""
    provider_metadata: Mapping[str, str] = field(default_factory=dict)
    finish_reason: str = ""
    error: tuple[str, str, bool] | None = None
    """(code, message, retryable) when the turn failed."""

    @property
    def failed(self) -> bool:
        return self.error is not None


@dataclass(frozen=True, slots=True)
class RuntimeHealth:
    kind: str
    healthy: bool
    version: str | None = None
    detail: str | None = None


# --- Tool invocation ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A tool the runtime wants run, before the platform has agreed to run it."""

    call_id: str
    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """What the platform did with a `ToolCall`.

    `refused` means a guardrail declined it - which is not the same as a tool
    that ran and failed, and the runtime is told the difference so it can react
    sensibly rather than retrying something it will never be allowed to do.
    """

    call_id: str
    tool_name: str
    ok: bool
    result: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    refused: bool = False
    duration_ms: int = 0


@runtime_checkable
class ToolInvoker(Protocol):
    """How an adapter asks the platform to execute a tool.

    Injected into adapters that support tool calling, so a runtime never reaches
    a platform service directly and never sees the guardrail pipeline that
    stands in front of one. An adapter that is handed no invoker simply offers
    no tools.
    """

    async def __call__(self, context: TurnRequest, call: ToolCall) -> ToolOutcome: ...


# --- The port -------------------------------------------------------------


@runtime_checkable
class AgentRuntime(Protocol):
    """Executes agent turns. Implementations must never touch Yuno tables."""

    kind: str

    async def health(self) -> RuntimeHealth: ...

    def execute_turn(self, request: TurnRequest) -> AsyncIterator[RuntimeEvent]:
        """Stream normalized events for one turn.

        Must terminate with exactly one `RuntimeCompleted` or `RuntimeFailed`,
        or raise one of the four `yuno.core.errors` runtime exceptions.
        """
        ...

    async def cancel(self, execution_id: str) -> None:
        """Best-effort cancellation. Must be safe to call for unknown ids."""
        ...


__all__ = [
    "AgentRuntime",
    "CostBudget",
    "GuardrailLimits",
    "HistoryMessage",
    "MemoryItem",
    "MemoryKindLiteral",
    "ModelSettings",
    "RuntimeCompleted",
    "RuntimeContext",
    "RuntimeDiagnostic",
    "RuntimeEvent",
    "RuntimeEventType",
    "RuntimeFailed",
    "RuntimeHealth",
    "RuntimeMemoryWrite",
    "RuntimeMessageRequested",
    "RuntimeResult",
    "RuntimeStarted",
    "RuntimeTextDelta",
    "RuntimeToolRequested",
    "RuntimeToolResult",
    "RuntimeUsage",
    "RuntimeUsageTotals",
    "ScheduleContext",
    "ToolCall",
    "ToolCallRecord",
    "ToolInvoker",
    "ToolOutcome",
    "ToolSpec",
    "TraceContext",
    "TurnRequest",
]
