"""The OpenClaw adapter, against a contract-accurate gateway double.

The double is an `httpx.MockTransport` speaking the exact shapes recorded in
`yuno/runtimes/openclaw/README.md`. That buys the one thing a live gateway
cannot: failure paths on demand, deterministically, in CI, with no credentials
and no model spend. The opt-in live smoke test in `test_openclaw_live.py` covers
the part a double cannot - that the real thing still speaks this dialect.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from yuno.core.errors import RuntimeProtocolError, RuntimeRejected, RuntimeUnavailable
from yuno.runtimes.base import (
    CostBudget,
    ModelSettings,
    RuntimeContext,
    ToolCall,
    ToolOutcome,
    ToolSpec,
    TraceContext,
)
from yuno.runtimes.openclaw.adapter import MAX_TOOL_ROUNDS, OpenClawRuntimeAdapter
from yuno.runtimes.openclaw.transport import OpenClawTransport

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def context(**overrides: object) -> RuntimeContext:
    base: dict[str, object] = {
        "execution_id": "exec-1",
        "agent_id": "11111111-1111-1111-1111-111111111111",
        "agent_slug": "researcher",
        "agent_name": "Researcher",
        "persona_prompt": "Be concise.",
        "model": ModelSettings(model="default"),
        "input_text": "Explain durability.",
        "deadline_at": datetime.now(UTC) + timedelta(minutes=5),
        "trace": TraceContext(correlation_id="corr-1"),
    }
    base.update(overrides)
    return RuntimeContext(**base)  # type: ignore[arg-type]


def stream_body(*frames: tuple[str, dict[str, Any]]) -> str:
    parts = [f"event: {event}\ndata: {json.dumps(data)}\n\n" for event, data in frames]
    return "".join(parts) + "data: [DONE]\n\n"


def adapter_for(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    tool_invoker: Any = None,
    stream: bool = True,
) -> OpenClawRuntimeAdapter:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://gateway:18789"
    )
    transport = OpenClawTransport(base_url="http://gateway:18789", client=client)
    return OpenClawRuntimeAdapter(
        transport,
        stream=stream,
        tool_invoker_factory=(lambda _ctx: tool_invoker) if tool_invoker else None,
    )


async def collect(adapter: OpenClawRuntimeAdapter, ctx: RuntimeContext) -> list[Any]:
    return [event async for event in adapter.execute_turn(ctx)]


def answered(text: str = "Durable means it survives a restart.") -> Callable[..., httpx.Response]:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=stream_body(
                ("response.created", {"type": "response.created"}),
                ("response.output_text.delta", {"delta": text}),
                (
                    "response.completed",
                    {
                        "response": {
                            "id": "resp_1",
                            "status": "completed",
                            "usage": {"input_tokens": 12, "output_tokens": 34},
                        }
                    },
                ),
            ),
            headers={"Content-Type": "text/event-stream"},
        )

    return handler


class TestHappyPath:
    async def test_a_turn_streams_text_and_completes(self) -> None:
        events = await collect(adapter_for(answered()), context())

        kinds = [event.type for event in events]
        assert kinds[0] == "started"
        assert "text_delta" in kinds
        assert kinds[-1] == "completed"

    async def test_the_answer_arrives_as_deltas(self) -> None:
        events = await collect(adapter_for(answered("Hello there")), context())

        text = "".join(e.text for e in events if e.type == "text_delta")
        assert text == "Hello there"

    async def test_usage_is_reported_when_the_provider_gives_it(self) -> None:
        events = await collect(adapter_for(answered()), context())

        usage = next(e for e in events if e.type == "usage")
        assert usage.input_tokens == 12
        assert usage.output_tokens == 34

    async def test_completion_carries_provider_metadata(self) -> None:
        events = await collect(adapter_for(answered()), context())

        completed = events[-1]
        assert completed.output_data["provider"] == "openclaw"
        assert completed.output_data["providerVersion"] == "2026.6.34"
        assert len(completed.output_data["workspaceDigest"]) == 64
        assert completed.output_data["latencyMs"] >= 0

    async def test_it_diagnoses_what_it_compiled(self) -> None:
        events = await collect(adapter_for(answered()), context())

        names = [e.name for e in events if e.type == "diagnostic"]
        assert names == ["workspace.compiled", "memory.compiled"]

    async def test_the_request_matches_the_documented_shape(self) -> None:
        seen: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen.update(json.loads(request.content))
            seen["_headers"] = dict(request.headers)
            seen["_url"] = str(request.url)
            return answered()(request)

        await collect(adapter_for(handler), context())

        assert seen["_url"].endswith("/v1/responses")
        assert seen["model"] == "openclaw/researcher"
        assert seen["stream"] is True
        assert "<<<SOUL.md>>>" in seen["instructions"]
        assert seen["_headers"]["x-openclaw-agent-id"] == "researcher"


class TestNonStreaming:
    async def test_a_non_streaming_turn_still_emits_one_delta(self) -> None:
        # Callers must never have to branch on transport.
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "id": "r1",
                    "status": "completed",
                    "output": [{"type": "message", "content": "one shot"}],
                },
            )

        events = await collect(adapter_for(handler, stream=False), context())

        assert "".join(e.text for e in events if e.type == "text_delta") == "one shot"
        assert events[-1].type == "completed"


class TestTools:
    async def test_a_requested_tool_is_executed_and_the_result_returned(self) -> None:
        calls: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            calls.append(body)
            if len(calls) == 1:
                return httpx.Response(
                    200,
                    text=stream_body(
                        (
                            "response.output_item.done",
                            {
                                "item": {
                                    "type": "function_call",
                                    "id": "call_1",
                                    "name": "calculator",
                                    "arguments": '{"expression": "2+2"}',
                                }
                            },
                        ),
                        ("response.completed", {"response": {"id": "r1", "status": "completed"}}),
                    ),
                )
            return answered("The answer is 4.")(request)

        async def invoker(_ctx: RuntimeContext, call: ToolCall) -> ToolOutcome:
            return ToolOutcome(
                call_id=call.call_id, tool_name=call.tool_name, ok=True, result={"result": 4}
            )

        events = await collect(
            adapter_for(handler, tool_invoker=invoker),
            context(tools=(ToolSpec(name="calculator"),)),
        )

        kinds = [e.type for e in events]
        assert "tool_requested" in kinds
        assert "tool_result" in kinds
        # The second request carries the result back as a function_call_output.
        assert calls[1]["input"][-1]["type"] == "function_call_output"
        assert json.loads(calls[1]["input"][-1]["output"]) == {"result": 4}

    async def test_a_refused_tool_is_reported_but_not_sent_back(self) -> None:
        calls: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(json.loads(request.content))
            if len(calls) == 1:
                return httpx.Response(
                    200,
                    text=stream_body(
                        (
                            "response.output_item.done",
                            {
                                "item": {
                                    "type": "function_call",
                                    "id": "call_1",
                                    "name": "shell",
                                    "arguments": "{}",
                                }
                            },
                        ),
                        ("response.completed", {"response": {"id": "r1", "status": "completed"}}),
                    ),
                )
            return answered()(request)

        async def refusing(_ctx: RuntimeContext, call: ToolCall) -> ToolOutcome:
            return ToolOutcome(
                call_id=call.call_id,
                tool_name=call.tool_name,
                ok=False,
                error="not allowed",
                refused=True,
            )

        events = await collect(
            adapter_for(handler, tool_invoker=refusing),
            context(tools=(ToolSpec(name="calculator"),)),
        )

        result = next(e for e in events if e.type == "tool_result")
        assert result.ok is False
        # Telling the model the tool ran would be a lie, so the loop stops here.
        assert len(calls) == 1

    async def test_no_tools_are_offered_when_the_budget_is_zero(self) -> None:
        seen: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen.update(json.loads(request.content))
            return answered()(request)

        await collect(
            adapter_for(handler),
            context(tools=(ToolSpec(name="calculator"),), budget=CostBudget(max_tool_calls=0)),
        )

        assert "tools" not in seen

    async def test_an_adapter_without_an_invoker_refuses_every_tool(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if b"function_call_output" in request.content:
                return answered()(request)
            return httpx.Response(
                200,
                text=stream_body(
                    (
                        "response.output_item.done",
                        {
                            "item": {
                                "type": "function_call",
                                "id": "c1",
                                "name": "calculator",
                                "arguments": "{}",
                            }
                        },
                    ),
                    ("response.completed", {"response": {"id": "r", "status": "completed"}}),
                ),
            )

        events = await collect(adapter_for(handler), context(tools=(ToolSpec(name="calculator"),)))

        result = next(e for e in events if e.type == "tool_result")
        assert result.ok is False
        assert "without tool access" in (result.error or "")

    async def test_a_tool_loop_cannot_run_forever(self) -> None:
        """A model that only ever asks for tools still terminates."""
        rounds = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal rounds
            rounds += 1
            return httpx.Response(
                200,
                text=stream_body(
                    (
                        "response.output_item.done",
                        {
                            "item": {
                                "type": "function_call",
                                "id": f"c{rounds}",
                                "name": "calculator",
                                "arguments": "{}",
                            }
                        },
                    ),
                    ("response.completed", {"response": {"id": "r", "status": "completed"}}),
                ),
            )

        async def invoker(_ctx: RuntimeContext, call: ToolCall) -> ToolOutcome:
            return ToolOutcome(call_id=call.call_id, tool_name=call.tool_name, ok=True)

        events = await collect(
            adapter_for(handler, tool_invoker=invoker),
            context(tools=(ToolSpec(name="calculator"),)),
        )

        assert rounds == MAX_TOOL_ROUNDS
        assert events[-1].type == "completed"


class TestFailures:
    async def test_a_failed_response_becomes_a_runtime_failure(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                text=stream_body(
                    (
                        "response.failed",
                        {
                            "response": {
                                "id": "r",
                                "status": "failed",
                                "error": {"message": "provider exploded"},
                            }
                        },
                    )
                ),
            )

        events = await collect(adapter_for(handler), context())

        failed = events[-1]
        assert failed.type == "failed"
        assert "provider exploded" in failed.message

    async def test_a_disabled_endpoint_says_how_to_enable_it(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, text="")

        with pytest.raises(RuntimeUnavailable, match="disabled by default"):
            await collect(adapter_for(handler), context())

    async def test_a_provider_error_is_a_rejection(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(502, json={"error": {"message": "upstream"}})

        with pytest.raises(RuntimeRejected):
            await collect(adapter_for(handler), context())

    async def test_a_bad_token_names_the_setting(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"error": {"message": "no"}})

        with pytest.raises(RuntimeUnavailable, match="OPENCLAW_GATEWAY_TOKEN"):
            await collect(adapter_for(handler), context())

    async def test_an_empty_stream_is_a_protocol_error(self) -> None:
        # Committing nothing as if it were an answer would be worse than failing.
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="data: [DONE]\n\n")

        with pytest.raises(RuntimeProtocolError):
            await collect(adapter_for(handler), context())

    async def test_an_expired_deadline_is_refused_before_any_request(self) -> None:
        called = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return answered()(request)

        with pytest.raises(RuntimeRejected, match="deadline"):
            await collect(
                adapter_for(handler, stream=False),
                context(deadline_at=datetime.now(UTC) - timedelta(seconds=1)),
            )

        assert called is False


class TestHealth:
    async def test_a_live_gateway_is_healthy(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"ok": True, "status": "live"})

        health = await adapter_for(handler).health()

        assert health.healthy is True
        assert health.kind == "openclaw"
        assert health.version == "2026.6.34"

    async def test_an_unreachable_gateway_degrades_without_raising(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        health = await adapter_for(handler).health()

        assert health.healthy is False
        assert "unreachable" in (health.detail or "")

    async def test_health_never_uses_a_completion_endpoint(self) -> None:
        # The gateway's own docs warn that this creates a session every probe.
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            return httpx.Response(200, json={"ok": True, "status": "live"})

        await adapter_for(handler).health()

        assert paths == ["/health"]


class TestCancellation:
    async def test_a_cancelled_turn_stops_emitting(self) -> None:
        adapter = adapter_for(answered())
        ctx = context()
        await adapter.cancel(ctx.execution_id)

        events = await collect(adapter, ctx)

        assert events[-1].type != "completed"
