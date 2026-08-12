"""Shared `AgentRuntime` contract suite.

Any adapter must satisfy these behaviours. Subclass `AgentRuntimeContract`, set
`runtime()` and, where the runtime cannot be steered into a failure mode, mark
the specific test as expected-skip with a documented reason.

Milestone 4 will subclass this for `OpenClawRuntimeAdapter` using captured
fixtures, so the same expectations cover fake and real runtimes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from yuno.core.errors import (
    AgentRuntimeError,
    RuntimeProtocolError,
    RuntimeRejected,
    RuntimeTimeout,
    RuntimeUnavailable,
)
from yuno.runtimes.base import (
    AgentRuntime,
    MemoryItem,
    ModelSettings,
    RuntimeCompleted,
    RuntimeEvent,
    RuntimeStarted,
    RuntimeTextDelta,
    RuntimeToolRequested,
    RuntimeToolResult,
    ToolSpec,
    TraceContext,
    TurnRequest,
)


def build_request(
    *,
    execution_id: str = "exec-1",
    input_text: str = "Explain why durable queues matter",
    tools: tuple[ToolSpec, ...] = (),
    memories: tuple[MemoryItem, ...] = (),
    input_data: dict[str, Any] | None = None,
    deadline_seconds: float = 30.0,
) -> TurnRequest:
    return TurnRequest(
        execution_id=execution_id,
        agent_id="00000000-0000-0000-0000-0000000000aa",
        agent_slug="researcher",
        agent_name="Researcher",
        persona_prompt="You are concise and factual.",
        model=ModelSettings(model="test-model", temperature=0.2),
        input_text=input_text,
        input_data=input_data or {},
        memories=memories,
        tools=tools,
        deadline_at=datetime.now(UTC) + timedelta(seconds=deadline_seconds),
        trace=TraceContext(correlation_id="corr-1"),
    )


async def collect(runtime: AgentRuntime, request: TurnRequest) -> list[RuntimeEvent]:
    return [event async for event in runtime.execute_turn(request)]


class AgentRuntimeContract:
    """Behaviours every adapter must exhibit."""

    def runtime(self) -> AgentRuntime:  # pragma: no cover - overridden
        raise NotImplementedError

    # --- health ------------------------------------------------------------

    async def test_health_reports_kind(self) -> None:
        health = await self.runtime().health()

        assert health.kind
        assert isinstance(health.healthy, bool)

    # --- successful streaming turn ----------------------------------------

    async def test_turn_starts_streams_and_completes(self) -> None:
        events = await collect(self.runtime(), build_request())

        assert isinstance(events[0], RuntimeStarted)
        assert isinstance(events[-1], RuntimeCompleted)
        assert any(isinstance(event, RuntimeTextDelta) for event in events)

    async def test_exactly_one_terminal_event(self) -> None:
        events = await collect(self.runtime(), build_request())

        terminal = [event for event in events if event.type in {"completed", "failed"}]
        assert len(terminal) == 1

    async def test_every_event_carries_the_execution_id(self) -> None:
        events = await collect(self.runtime(), build_request(execution_id="exec-42"))

        assert {getattr(event, "execution_id", None) for event in events} == {"exec-42"}

    async def test_streamed_text_matches_final_output(self) -> None:
        events = await collect(self.runtime(), build_request())

        streamed = "".join(event.text for event in events if isinstance(event, RuntimeTextDelta))
        completed = next(event for event in events if isinstance(event, RuntimeCompleted))
        assert streamed == completed.output_text

    # --- tool requests -----------------------------------------------------

    async def test_tool_request_is_paired_with_a_result(self) -> None:
        request = build_request(tools=(ToolSpec(name="memory_search"),))

        events = await collect(self.runtime(), request)

        requested = [e for e in events if isinstance(e, RuntimeToolRequested)]
        results = [e for e in events if isinstance(e, RuntimeToolResult)]
        assert requested, "runtime never requested the offered tool"
        assert {event.call_id for event in requested} == {event.call_id for event in results}

    async def test_no_tool_events_when_no_tools_are_allowed(self) -> None:
        events = await collect(self.runtime(), build_request(tools=()))

        assert not [e for e in events if isinstance(e, RuntimeToolRequested)]

    # --- failure classification -------------------------------------------

    @pytest.mark.parametrize(
        ("directive", "expected"),
        [
            ("[[fail]]", RuntimeRejected),
            ("[[unavailable]]", RuntimeUnavailable),
            ("[[timeout]]", RuntimeTimeout),
            ("[[garbled]]", RuntimeProtocolError),
        ],
    )
    async def test_failures_map_to_the_runtime_error_contract(
        self, directive: str, expected: type[AgentRuntimeError]
    ) -> None:
        request = build_request(input_text=f"do something {directive}")

        with pytest.raises(expected):
            await collect(self.runtime(), request)

    async def test_retryability_is_declared(self) -> None:
        with pytest.raises(AgentRuntimeError) as unavailable:
            await collect(self.runtime(), build_request(input_text="[[unavailable]]"))
        with pytest.raises(AgentRuntimeError) as rejected:
            await collect(self.runtime(), build_request(input_text="[[fail]]"))

        assert unavailable.value.retryable is True
        assert rejected.value.retryable is False

    # --- cancellation ------------------------------------------------------

    async def test_cancel_is_safe_for_unknown_executions(self) -> None:
        await self.runtime().cancel("never-existed")

    async def test_cancelled_turn_stops_streaming(self) -> None:
        runtime = self.runtime()
        request = build_request(execution_id="exec-cancel")
        await runtime.cancel("exec-cancel")

        events = await collect(runtime, request)

        assert not any(isinstance(event, RuntimeCompleted) for event in events)
