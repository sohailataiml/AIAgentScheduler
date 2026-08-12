"""Streaming one agent turn.

Extracted from the executor so that node dispatch stays readable: this module
owns everything between "the node is claimed" and "we have an outcome", and
nothing about leases, graph advancement, or run status.

No database transaction is ever open while the runtime is streaming. Events are
appended in short transactions between chunks, which is what makes the turn
watchable over SSE without holding a connection for its whole duration.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import TYPE_CHECKING, Any, Protocol

from yuno.core.errors import AgentRuntimeError, RuntimeProtocolError
from yuno.core.logging import get_logger
from yuno.db.session import unit_of_work
from yuno.domain import event_types
from yuno.domain.guardrails import (
    GuardrailVerdict,
    check_pre_runtime,
    check_tool_budget,
    check_tool_request,
    filter_tools,
)
from yuno.observability.metrics import RUNTIME_TURNS
from yuno.runtimes.base import (
    AgentRuntime,
    CostBudget,
    GuardrailLimits,
    HistoryMessage,
    ModelSettings,
    RuntimeCompleted,
    RuntimeDiagnostic,
    RuntimeFailed,
    RuntimeMessageRequested,
    RuntimeStarted,
    RuntimeTextDelta,
    RuntimeToolRequested,
    RuntimeToolResult,
    RuntimeUsage,
    TraceContext,
    TurnRequest,
)
from yuno.services.events import EventService, notify
from yuno.services.memories import MemoryService
from yuno.services.nodes import NodeOutcome, render_agent_input
from yuno.services.tools import describe_tools

if TYPE_CHECKING:  # pragma: no cover - typing only
    from yuno.services.execution import ClaimedNode

logger = get_logger("yuno.agent_turn")

DELTA_FLUSH_CHARS = 240
DELTA_FLUSH_SECONDS = 0.4

# A runtime may surface these and only these. An allowlist rather than a
# pass-through, so an adapter cannot invent an event type the platform does not
# already understand, or forge one that means something else.
DIAGNOSTIC_EVENTS: dict[str, str] = {
    event_types.WORKSPACE_COMPILED: event_types.WORKSPACE_COMPILED,
    event_types.MEMORY_COMPILED: event_types.MEMORY_COMPILED,
}


class Heartbeat(Protocol):
    """Renews the node lease. Raises when the lease has been lost."""

    async def __call__(self, last: float) -> float: ...


class AgentTurnRunner:
    """Streams one turn and normalises it into a `NodeOutcome`."""

    def __init__(self, runtime: AgentRuntime) -> None:
        self._runtime = runtime

    async def run(self, claimed: ClaimedNode, *, heartbeat: Heartbeat) -> NodeOutcome:
        if claimed.policies is None:
            return NodeOutcome(
                failure=(
                    "agent_unavailable",
                    "This node references an agent that no longer exists.",
                    False,
                )
            )

        request, verdicts = await self._build_request(claimed)
        outcome = NodeOutcome(guardrail_verdicts=list(verdicts))
        blocked = next((v for v in verdicts if not v.allowed), None)
        if blocked is not None:
            # Nothing is sent to the runtime. The verdict travels with the
            # outcome so the settle records it in the same transaction.
            outcome.failure = ("guardrail_blocked", blocked.reason, False)
            RUNTIME_TURNS.labels(self._runtime.kind, "blocked").inc()
            return outcome

        buffer = _DeltaBuffer()
        last_heartbeat = time.monotonic()

        RUNTIME_TURNS.labels(self._runtime.kind, "started").inc()
        try:
            async for event in self._runtime.execute_turn(request):
                await self._handle_event(claimed, event, outcome, buffer)
                if buffer.should_flush():
                    await self._flush_delta(claimed, buffer)
                last_heartbeat = await heartbeat(last_heartbeat)
        except AgentRuntimeError as error:
            await self._flush_delta(claimed, buffer)
            outcome.failure = (error.code, error.message, error.retryable)
            RUNTIME_TURNS.labels(self._runtime.kind, "failed").inc()
            return outcome
        except asyncio.CancelledError:
            await self._runtime.cancel(str(claimed.execution_id))
            raise

        await self._flush_delta(claimed, buffer)

        if outcome.failure is None and not outcome.data.get("completed"):
            # A stream that ends without a terminal event is a protocol break,
            # not a success: committing partial text would be worse than failing.
            outcome.failure = (
                "runtime_protocol_error",
                "The runtime stream ended without a completion event.",
                False,
            )
        RUNTIME_TURNS.labels(self._runtime.kind, "failed" if outcome.failure else "succeeded").inc()
        return outcome

    async def _build_request(
        self, claimed: ClaimedNode
    ) -> tuple[TurnRequest, list[GuardrailVerdict]]:
        assert claimed.policies is not None
        policies = claimed.policies

        async with unit_of_work() as session:
            memories = await MemoryService(
                session, workspace_id=claimed.workspace_id
            ).select_for_turn(
                claimed.agent_id,
                policy=policies.memory,
                scope_ref=str(claimed.run_id),
                conversation_id=claimed.conversation_id,
            )

        input_text = render_agent_input(claimed.node_input, claimed.input_template)
        # The prompt is checked as assembled, not as received: retrieval can
        # push a within-limits input over the budget.
        assembled = "\n".join(
            [policies.persona.persona_prompt, *(item.content for item in memories), input_text]
        )
        verdict = check_pre_runtime(assembled, policies.guardrails)

        request = TurnRequest(
            execution_id=str(claimed.execution_id),
            agent_id=str(claimed.agent_id),
            agent_slug=claimed.agent_slug,
            agent_name=claimed.agent_name,
            persona_prompt=policies.persona.persona_prompt,
            model=ModelSettings(
                model=policies.persona.model,
                temperature=policies.persona.temperature,
                max_output_tokens=policies.persona.max_output_tokens,
            ),
            input_text=input_text,
            input_data=dict(claimed.node_input.get("context", {})),
            memories=tuple(memories),
            tools=describe_tools(filter_tools(policies.tools)),
            history=(HistoryMessage(role="user", content=input_text, author="workflow"),),
            deadline_at=claimed.deadline_at,
            trace=TraceContext(correlation_id=claimed.correlation_id),
            workspace_id=str(claimed.workspace_id),
            run_id=str(claimed.run_id),
            workflow_id=str(claimed.workflow_id) if claimed.workflow_id else None,
            node_key=claimed.node_key,
            conversation_id=claimed.conversation_id,
            guardrails=GuardrailLimits(
                max_output_chars=policies.guardrails.max_output_chars,
                max_tool_calls=policies.tools.max_calls_per_turn,
                redact_secrets=policies.guardrails.redact_secrets,
            ),
            budget=CostBudget(
                max_output_tokens=policies.persona.max_output_tokens,
                max_seconds=policies.runtime.timeout_seconds,
                max_tool_calls=policies.tools.max_calls_per_turn,
            ),
            metadata={
                "nodeKey": claimed.node_key,
                "iteration": str(claimed.iteration),
                "attempt": str(claimed.attempt),
            },
        )
        return request, [verdict] if verdict.is_noteworthy else []

    async def _handle_event(
        self,
        claimed: ClaimedNode,
        event: Any,
        outcome: NodeOutcome,
        buffer: _DeltaBuffer,
    ) -> None:
        if isinstance(event, RuntimeStarted):
            await append_node_event(
                claimed,
                event_types.RUNTIME_STARTED,
                {"runtime": self._runtime.kind},
            )
            return
        if isinstance(event, RuntimeDiagnostic):
            mapped = DIAGNOSTIC_EVENTS.get(event.name)
            if mapped is None:
                logger.warning("runtime.unknown_diagnostic", name=event.name)
                return
            await append_node_event(claimed, mapped, dict(event.detail))
            return
        if isinstance(event, RuntimeTextDelta):
            outcome.text += event.text
            buffer.add(event.text)
            return
        if isinstance(event, RuntimeUsage):
            outcome.input_tokens = event.input_tokens
            outcome.output_tokens = event.output_tokens
            await append_node_event(
                claimed,
                event_types.RUNTIME_USAGE,
                {"inputTokens": event.input_tokens, "outputTokens": event.output_tokens},
            )
            return
        if isinstance(event, RuntimeToolRequested):
            # The runtime was handed a filtered list, but a runtime asking for
            # something outside it is exactly what a guardrail is for.
            assert claimed.policies is not None
            budget = check_tool_budget(outcome.tool_calls, claimed.policies.tools)
            allowed = (
                budget
                if not budget.allowed
                else check_tool_request(event.tool_name, claimed.policies.tools)
            )
            if not allowed.allowed:
                outcome.guardrail_verdicts.append(allowed)
                await append_node_event(
                    claimed,
                    event_types.GUARDRAIL_BLOCKED,
                    {
                        "stage": allowed.stage.value,
                        "rule": allowed.rule,
                        "subject": allowed.subject,
                        "reason": allowed.reason,
                    },
                )
                return
            outcome.tool_calls += 1
            await append_node_event(
                claimed,
                event_types.TOOL_REQUESTED,
                {"callId": event.call_id, "tool": event.tool_name, "arguments": event.arguments},
            )
            return
        if isinstance(event, RuntimeToolResult):
            await append_node_event(
                claimed,
                event_types.TOOL_RESULT,
                {
                    "callId": event.call_id,
                    "tool": event.tool_name,
                    "ok": event.ok,
                    "error": event.error,
                },
            )
            return
        if isinstance(event, RuntimeMessageRequested):
            # Collected, not written. The message becomes durable in the same
            # transaction that commits the turn, so a turn that later fails
            # cannot leave a message behind.
            outcome.message_requests.append(event)
            await append_node_event(
                claimed,
                event_types.MESSAGE_REQUESTED,
                {"recipientSlug": event.recipient_slug, "subject": event.subject},
            )
            return
        if isinstance(event, RuntimeCompleted):
            outcome.data = {**event.output_data, "completed": True}
            outcome.memory_writes = list(event.memory_writes)
            await append_node_event(
                claimed,
                event_types.RUNTIME_COMPLETED,
                {
                    "runtime": self._runtime.kind,
                    "toolCalls": outcome.tool_calls,
                    **{
                        key: value
                        for key, value in event.output_data.items()
                        if key in ("provider", "providerVersion", "workspaceDigest", "latencyMs")
                    },
                },
            )
            return
        if isinstance(event, RuntimeFailed):
            outcome.failure = (event.code, event.message, event.retryable)
            await append_node_event(
                claimed,
                event_types.RUNTIME_FAILED,
                {
                    "runtime": self._runtime.kind,
                    "code": event.code,
                    "retryable": event.retryable,
                },
            )
            return
        raise RuntimeProtocolError(f"unrecognised runtime event: {type(event).__name__}")

    async def _flush_delta(self, claimed: ClaimedNode, buffer: _DeltaBuffer) -> None:
        chunk = buffer.take()
        if chunk:
            await append_node_event(claimed, event_types.RUNTIME_DELTA, {"text": chunk})


async def append_node_event(claimed: ClaimedNode, event_type: str, payload: dict[str, Any]) -> None:
    """Append one event in its own short transaction, then wake listeners."""
    async with unit_of_work() as session:
        events = EventService(session)
        events.append(
            workspace_id=claimed.workspace_id,
            type=event_type,
            payload={**payload, "nodeKey": claimed.node_key, "iteration": claimed.iteration},
            correlation_id=claimed.correlation_id,
            run_id=claimed.run_id,
            run_node_id=claimed.node_id,
            agent_id=claimed.agent_id if claimed.agent_id != uuid.UUID(int=0) else None,
        )
        pending = events.pending
    await notify(pending)


class _DeltaBuffer:
    """Coalesces streamed text so the event log stays bounded."""

    def __init__(
        self, *, max_chars: int = DELTA_FLUSH_CHARS, max_seconds: float = DELTA_FLUSH_SECONDS
    ) -> None:
        self._chunks: list[str] = []
        self._length = 0
        self._max_chars = max_chars
        self._max_seconds = max_seconds
        self._since = time.monotonic()

    def add(self, text: str) -> None:
        self._chunks.append(text)
        self._length += len(text)

    def should_flush(self) -> bool:
        if not self._chunks:
            return False
        return (
            self._length >= self._max_chars or time.monotonic() - self._since >= self._max_seconds
        )

    def take(self) -> str:
        if not self._chunks:
            return ""
        chunk = "".join(self._chunks)
        self._chunks.clear()
        self._length = 0
        self._since = time.monotonic()
        return chunk


__all__ = ["DELTA_FLUSH_CHARS", "AgentTurnRunner", "append_node_event"]
