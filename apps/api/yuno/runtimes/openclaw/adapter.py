"""The OpenClaw runtime adapter.

Implements the same `AgentRuntime` port as the fake runtime, so the platform
selects between them by configuration and nothing above the port changes. It:

* compiles the turn into workspace artifacts (`workspace.py`);
* sends them to the gateway as `instructions` (`protocol.py`, `transport.py`);
* streams the answer back as normalised `RuntimeEvent`s;
* runs whatever tools the model asks for, through the injected `ToolInvoker`.

It deliberately does **not** store workflow state, write memory, schedule work,
retry, or publish messages. Those are the platform's, and an adapter that did
any of them would have quietly become a second orchestrator.

Tool calling on this endpoint is turn-based: the model returns a `function_call`,
the caller executes it and sends a `function_call_output` on a *follow-up*
request. That loop lives here, bounded by the platform's own tool budget.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

from yuno.core.config import Settings
from yuno.core.errors import RuntimeProtocolError, RuntimeRejected
from yuno.core.logging import get_logger
from yuno.runtimes.base import (
    AgentRuntime,
    RuntimeCompleted,
    RuntimeDiagnostic,
    RuntimeEvent,
    RuntimeFailed,
    RuntimeHealth,
    RuntimeStarted,
    RuntimeTextDelta,
    RuntimeToolRequested,
    RuntimeToolResult,
    RuntimeUsage,
    ToolCall,
    ToolInvoker,
    ToolOutcome,
    TurnRequest,
)
from yuno.runtimes.openclaw import protocol
from yuno.runtimes.openclaw.transport import OpenClawTransport, default_base_url
from yuno.runtimes.openclaw.workspace import WorkspaceBuilder

logger = get_logger("yuno.runtime.openclaw")

OPENCLAW_RUNTIME_KIND = "openclaw"
PINNED_VERSION = "2026.6.34"
"""The version this adapter was written against. See README.md."""

MAX_TOOL_ROUNDS = 8
"""Hard ceiling on tool round trips, independent of the agent's own budget.

A backstop, not the policy: the per-turn budget in `ToolBridge` normally stops
things first. This exists so a runtime that ignores refusals still terminates.
"""


class OpenClawRuntimeAdapter:
    """Executes agent turns on an OpenClaw gateway."""

    kind = OPENCLAW_RUNTIME_KIND

    def __init__(
        self,
        transport: OpenClawTransport,
        *,
        builder: WorkspaceBuilder | None = None,
        tool_invoker_factory: Callable[[TurnRequest], ToolInvoker] | None = None,
        version: str = PINNED_VERSION,
        stream: bool = True,
    ) -> None:
        self._transport = transport
        self._builder = builder or WorkspaceBuilder()
        # A *factory*, not an invoker: the tool budget is per turn, so a shared
        # bridge would let one turn spend another turn's allowance.
        self._tool_invoker_factory = tool_invoker_factory
        self._version = version
        self._stream = stream
        self._cancelled: set[str] = set()

    # --- port -------------------------------------------------------------

    async def health(self) -> RuntimeHealth:
        healthy, detail = await self._transport.health()
        return RuntimeHealth(kind=self.kind, healthy=healthy, version=self._version, detail=detail)

    async def cancel(self, execution_id: str) -> None:
        """Best-effort cancellation.

        The endpoint has no documented cancel, so this stops *us* consuming the
        stream. Marking it is honest about what we can actually guarantee: the
        gateway may still finish the turn on its own time, and the platform
        already ignores late results via the lease.
        """
        self._cancelled.add(execution_id)

    async def execute_turn(self, request: TurnRequest) -> AsyncIterator[RuntimeEvent]:
        started = time.monotonic()
        workspace = self._builder.build(request)
        invoker = (
            self._tool_invoker_factory(request) if self._tool_invoker_factory is not None else None
        )

        logger.info(
            "runtime.workspace_compiled",
            execution_id=request.execution_id,
            agent=request.agent_slug,
            **{str(k): v for k, v in workspace.summary().items()},
        )

        yield RuntimeStarted(execution_id=request.execution_id)
        yield RuntimeDiagnostic(
            execution_id=request.execution_id,
            name="workspace.compiled",
            detail={str(k): v for k, v in workspace.summary().items()},
        )
        yield RuntimeDiagnostic(
            execution_id=request.execution_id,
            name="memory.compiled",
            detail={
                "pinned": len(request.pinned_memories),
                "summaries": len(request.summaries),
                "facts": len(request.facts),
                "workingEntries": len(request.working_memories),
                "conversationId": request.conversation_id,
            },
        )

        streamed: list[str] = []
        usage_in = 0
        usage_out = 0
        outcomes: list[ToolOutcome] = []
        previous_response_id = ""

        for _round in range(MAX_TOOL_ROUNDS):
            body = protocol.build_request(
                request,
                instructions=workspace.render(),
                agent_id=self._agent_id(request),
                stream=self._stream,
                tools=self._offered_tools(request),
                tool_outcomes=outcomes,
                previous_response_id=previous_response_id,
            )
            outcomes = []

            if self._stream:
                payload, deltas = await self._stream_once(request, body)
                for chunk in deltas:
                    streamed.append(chunk)
                    yield RuntimeTextDelta(execution_id=request.execution_id, text=chunk)
            else:
                payload = protocol.parse_response(
                    await self._transport.post_response(
                        body,
                        agent_id=self._agent_id(request),
                        timeout_seconds=self._remaining(request),
                    )
                )
                if payload.text:
                    streamed.append(payload.text)
                    yield RuntimeTextDelta(execution_id=request.execution_id, text=payload.text)

            usage_in += payload.input_tokens
            usage_out += payload.output_tokens
            previous_response_id = payload.response_id or previous_response_id

            if payload.status == "failed" or payload.error:
                yield RuntimeFailed(
                    execution_id=request.execution_id,
                    code="runtime_rejected",
                    message=payload.error or "OpenClaw reported a failed response.",
                    retryable=False,
                )
                return

            if request.execution_id in self._cancelled:
                return

            if not payload.tool_requests:
                break

            # The model asked for tools. Run them, then loop with the results.
            async for event, outcome in self._run_tools(request, payload.tool_requests, invoker):
                if outcome is not None:
                    outcomes.append(outcome)
                yield event

            if not outcomes:
                # Every call was refused and nothing came back to send. Looping
                # again would ask the same question and get the same answer.
                break
        else:
            logger.warning(
                "runtime.tool_rounds_exhausted",
                execution_id=request.execution_id,
                rounds=MAX_TOOL_ROUNDS,
            )

        if usage_in or usage_out:
            yield RuntimeUsage(
                execution_id=request.execution_id,
                input_tokens=usage_in,
                output_tokens=usage_out,
            )

        yield RuntimeCompleted(
            execution_id=request.execution_id,
            # Agrees with what was streamed, so a consumer can use either and
            # the shared runtime contract holds for both adapters.
            output_text="".join(streamed),
            output_data={
                "provider": self.kind,
                "providerVersion": self._version,
                "workspaceDigest": workspace.digest,
                "latencyMs": int((time.monotonic() - started) * 1000),
                "responseId": previous_response_id,
                "textReceived": bool(streamed),
            },
        )

    # --- internals --------------------------------------------------------

    async def _stream_once(
        self, request: TurnRequest, body: dict[str, Any]
    ) -> tuple[protocol.ResponsePayload, list[str]]:
        """Consume one SSE stream into (terminal payload, text chunks).

        Buffering the deltas rather than yielding through keeps this method a
        plain coroutine, so `execute_turn` stays the single async generator and
        the tool loop below it reads as ordinary control flow.
        """
        deltas: list[str] = []
        tool_requests: list[protocol.ToolRequest] = []
        payload = protocol.ResponsePayload()

        lines: list[str] = []
        async for line in self._transport.stream_response(
            body, agent_id=self._agent_id(request), timeout_seconds=self._remaining(request)
        ):
            if request.execution_id in self._cancelled:
                break
            lines.append(line)

        for frame in protocol.parse_sse_lines(iter(lines)):
            if frame.event == protocol.EVENT_TEXT_DELTA:
                chunk = protocol.delta_text(frame)
                if chunk:
                    deltas.append(chunk)
            elif frame.event == protocol.EVENT_OUTPUT_ITEM_DONE:
                finished = protocol.finished_tool_request(frame)
                if finished is not None:
                    tool_requests.append(finished)
            elif frame.event in (protocol.EVENT_COMPLETED, protocol.EVENT_FAILED):
                payload = protocol.completed_payload(frame)
                if frame.event == protocol.EVENT_FAILED and not payload.error:
                    payload = protocol.ResponsePayload(
                        response_id=payload.response_id,
                        status="failed",
                        error="OpenClaw reported response.failed without a message.",
                    )

        if request.execution_id in self._cancelled:
            # Cancelled mid-stream. There is nothing to report and nothing wrong:
            # treating a short stream as a protocol violation would turn every
            # cancellation into a spurious failure.
            return payload, deltas

        if not payload.status and not deltas and not tool_requests:
            raise RuntimeProtocolError(
                "The OpenClaw stream ended without a terminal event or any content."
            )

        # Tool calls seen mid-stream win: a terminal frame may summarise them,
        # but the streamed items are what actually arrived.
        merged = tool_requests or list(payload.tool_requests)
        return (
            protocol.ResponsePayload(
                response_id=payload.response_id,
                status=payload.status or "completed",
                text=payload.text,
                tool_requests=tuple(merged),
                input_tokens=payload.input_tokens,
                output_tokens=payload.output_tokens,
                error=payload.error,
            ),
            deltas,
        )

    async def _run_tools(
        self,
        request: TurnRequest,
        requests: Sequence[protocol.ToolRequest],
        invoker: ToolInvoker | None,
    ) -> AsyncIterator[tuple[RuntimeEvent, ToolOutcome | None]]:
        """Execute requested tools through the platform, emitting events for each.

        A refused call still produces a `tool_result` event so the timeline shows
        it, but no `function_call_output`: sending one would tell the model the
        tool ran.
        """
        for call in requests:
            yield (
                RuntimeToolRequested(
                    execution_id=request.execution_id,
                    call_id=call.call_id,
                    tool_name=call.name,
                    arguments=call.arguments,
                ),
                None,
            )

            if invoker is None:
                outcome = ToolOutcome(
                    call_id=call.call_id,
                    tool_name=call.name,
                    ok=False,
                    error="This runtime was configured without tool access.",
                    refused=True,
                )
            else:
                outcome = await invoker(
                    request,
                    ToolCall(
                        call_id=call.call_id,
                        tool_name=call.name,
                        arguments=call.arguments,
                    ),
                )

            yield (
                RuntimeToolResult(
                    execution_id=request.execution_id,
                    call_id=outcome.call_id,
                    tool_name=outcome.tool_name,
                    ok=outcome.ok,
                    result=outcome.result,
                    error=outcome.error,
                ),
                None if outcome.refused else outcome,
            )

    @staticmethod
    def _agent_id(request: TurnRequest) -> str:
        """Which OpenClaw agent runs this turn.

        The Yuno slug, so a gateway operator can configure a matching agent and
        recognise it in gateway logs. Falls back to the gateway default when the
        slug is unusable.
        """
        return request.agent_slug or ""

    @staticmethod
    def _offered_tools(request: TurnRequest) -> Sequence[Any]:
        """Tools to expose, or none when the budget is already zero.

        Offering a tool the guardrail would refuse on sight wastes a round trip
        and teaches the model to ask for things it cannot have.
        """
        if request.budget.max_tool_calls <= 0:
            return ()
        return request.tools

    @staticmethod
    def _remaining(request: TurnRequest) -> float:
        """Seconds left before the run deadline, so a turn cannot outlive it.

        Refusing up front rather than starting a request we already know will be
        discarded: the platform ignores a late result anyway, so spending model
        tokens on one would be pure waste.
        """
        from datetime import UTC, datetime

        seconds = (request.deadline_at - datetime.now(UTC)).total_seconds()
        if seconds <= 0:
            raise RuntimeRejected("The run deadline passed before the turn could start.")
        return seconds


def build_openclaw_runtime(settings: Settings) -> AgentRuntime:
    """Factory used by the runtime registry.

    Reads configuration only; constructing this must not touch the network, so a
    misconfigured gateway surfaces as a degraded readiness probe rather than a
    boot failure.
    """
    from yuno.core.errors import ValidationFailedError
    from yuno.services.tool_bridge import ToolBridge

    if settings.openclaw_transport != "http":
        # Fail loudly rather than quietly falling back to HTTP. A configuration
        # switch that is silently ignored is worse than one that is not offered:
        # the operator would believe they had chosen something. The CLI
        # transport is deliberately deferred - see ADR 0001, "Alternatives".
        raise ValidationFailedError(
            f"OPENCLAW_TRANSPORT='{settings.openclaw_transport}' is not implemented. "
            "Milestone 4 ships the HTTP gateway transport only; set OPENCLAW_TRANSPORT=http.",
            details={"supported": ["http"]},
        )

    base_url = settings.openclaw_base_url.strip() or default_base_url()
    transport = OpenClawTransport(
        base_url=base_url,
        token=settings.openclaw_gateway_token,
        timeout_seconds=settings.openclaw_timeout_seconds,
    )

    def bridge_for(context: TurnRequest) -> ToolInvoker:
        """One bridge per turn, so the tool budget is actually per turn."""
        import uuid as _uuid

        from yuno.domain.policies import ToolPolicy

        return ToolBridge(
            policy=ToolPolicy(
                allowed=[tool.name for tool in context.tools],
                max_calls_per_turn=context.budget.max_tool_calls,
            ),
            agent_id=_uuid.UUID(context.agent_id) if context.agent_id else None,
            workspace_id=(_uuid.UUID(context.workspace_id) if context.workspace_id else None),
        )

    return OpenClawRuntimeAdapter(transport, tool_invoker_factory=bridge_for)


__all__ = [
    "MAX_TOOL_ROUNDS",
    "OPENCLAW_RUNTIME_KIND",
    "PINNED_VERSION",
    "OpenClawRuntimeAdapter",
    "build_openclaw_runtime",
]
