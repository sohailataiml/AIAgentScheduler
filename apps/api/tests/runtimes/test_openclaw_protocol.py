"""The OpenResponses wire format.

Every payload here mirrors a shape documented in
`node_modules/openclaw/docs/gateway/openresponses-http-api.md` at
`openclaw@2026.6.34`. When the pin moves, these are the tests that should fail
first - which is the point of writing them against shapes rather than against a
live gateway.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from yuno.core.errors import (
    RuntimeProtocolError,
    RuntimeRejected,
    RuntimeUnavailable,
)
from yuno.runtimes.base import (
    CostBudget,
    HistoryMessage,
    ModelSettings,
    RuntimeContext,
    ToolOutcome,
    ToolSpec,
    TraceContext,
)
from yuno.runtimes.openclaw import protocol

DEADLINE = datetime.now(UTC) + timedelta(minutes=5)


def context(**overrides: object) -> RuntimeContext:
    base: dict[str, object] = {
        "execution_id": "exec-1",
        "agent_id": "agent-1",
        "agent_slug": "researcher",
        "agent_name": "Researcher",
        "persona_prompt": "Be concise.",
        "model": ModelSettings(model="default", temperature=0.3),
        "input_text": "Explain durability.",
        "deadline_at": DEADLINE,
        "trace": TraceContext(correlation_id="corr-1"),
    }
    base.update(overrides)
    return RuntimeContext(**base)  # type: ignore[arg-type]


def sse(*frames: tuple[str, dict[str, object]], done: bool = True) -> list[str]:
    """Render frames the way the gateway does: event, data, blank line."""
    lines: list[str] = []
    for event, data in frames:
        lines += [f"event: {event}", f"data: {json.dumps(data)}", ""]
    if done:
        lines += ["data: [DONE]", ""]
    return lines


class TestBuildRequest:
    def test_it_targets_the_agent_by_slug(self) -> None:
        body = protocol.build_request(
            context(), instructions="SOUL", agent_id="researcher", stream=True
        )

        assert body["model"] == "openclaw/researcher"

    def test_compiled_artifacts_go_in_instructions(self) -> None:
        # `instructions` is documented as merged into the system prompt, which
        # is exactly where a compiled workspace belongs.
        body = protocol.build_request(
            context(), instructions="<<<SOUL.md>>>", agent_id="a", stream=False
        )

        assert body["instructions"] == "<<<SOUL.md>>>"

    def test_the_prompt_becomes_a_user_message_item(self) -> None:
        body = protocol.build_request(context(), instructions="", agent_id="a", stream=False)

        assert body["input"] == [
            {"type": "message", "role": "user", "content": "Explain durability."}
        ]

    def test_agent_history_is_relabelled_assistant(self) -> None:
        # Yuno says "agent"; the wire format says "assistant".
        body = protocol.build_request(
            context(
                history=(
                    HistoryMessage(role="user", content="hi"),
                    HistoryMessage(role="agent", content="hello"),
                )
            ),
            instructions="",
            agent_id="a",
            stream=False,
        )

        assert [item["role"] for item in body["input"]] == ["user", "assistant"]

    def test_tools_are_sent_as_function_definitions(self) -> None:
        body = protocol.build_request(
            context(),
            instructions="",
            agent_id="a",
            stream=False,
            tools=[ToolSpec(name="calculator", description="Maths.")],
        )

        assert body["tools"] == [
            {"type": "function", "name": "calculator", "description": "Maths."}
        ]
        assert body["tool_choice"] == "auto"

    def test_no_tools_means_no_tool_fields_at_all(self) -> None:
        body = protocol.build_request(context(), instructions="", agent_id="a", stream=False)

        assert "tools" not in body
        assert "tool_choice" not in body

    def test_tool_results_are_returned_as_function_call_output(self) -> None:
        body = protocol.build_request(
            context(),
            instructions="",
            agent_id="a",
            stream=False,
            tool_outcomes=[
                ToolOutcome(call_id="call_1", tool_name="calculator", ok=True, result={"result": 4})
            ],
        )

        last = body["input"][-1]
        assert last["type"] == "function_call_output"
        assert last["call_id"] == "call_1"
        assert json.loads(last["output"]) == {"result": 4}

    def test_a_failed_tool_reports_its_error_to_the_model(self) -> None:
        body = protocol.build_request(
            context(),
            instructions="",
            agent_id="a",
            stream=False,
            tool_outcomes=[
                ToolOutcome(
                    call_id="c1", tool_name="calculator", ok=False, error="division by zero"
                )
            ],
        )

        assert json.loads(body["input"][-1]["output"]) == {"error": "division by zero"}

    def test_a_conversation_gets_a_stable_session_key(self) -> None:
        body = protocol.build_request(
            context(conversation_id="thread-7"),
            instructions="",
            agent_id="a",
            stream=False,
        )

        assert body["user"] == "thread-7"

    def test_a_one_off_turn_sends_no_session_key(self) -> None:
        body = protocol.build_request(context(), instructions="", agent_id="a", stream=False)

        assert "user" not in body

    def test_the_output_token_budget_is_forwarded(self) -> None:
        body = protocol.build_request(
            context(budget=CostBudget(max_output_tokens=256)),
            instructions="",
            agent_id="a",
            stream=False,
        )

        assert body["max_output_tokens"] == 256


class TestParseResponse:
    def test_it_reads_assistant_text_and_usage(self) -> None:
        payload = protocol.parse_response(
            {
                "id": "resp_1",
                "status": "completed",
                "output": [{"type": "message", "role": "assistant", "content": "the answer"}],
                "usage": {"input_tokens": 10, "output_tokens": 20},
            }
        )

        assert payload.text == "the answer"
        assert payload.input_tokens == 10
        assert payload.output_tokens == 20
        assert payload.response_id == "resp_1"

    def test_it_reads_a_function_call(self) -> None:
        payload = protocol.parse_response(
            {
                "output": [
                    {
                        "type": "function_call",
                        "id": "call_9",
                        "name": "calculator",
                        "arguments": '{"expression": "2+2"}',
                    }
                ]
            }
        )

        assert len(payload.tool_requests) == 1
        call = payload.tool_requests[0]
        assert call.name == "calculator"
        assert call.arguments == {"expression": "2+2"}

    def test_arguments_are_a_json_string_on_the_wire(self) -> None:
        # Documented as a string; a dict is accepted defensively.
        payload = protocol.parse_response(
            {"output": [{"type": "function_call", "id": "c", "name": "t", "arguments": {"a": 1}}]}
        )

        assert payload.tool_requests[0].arguments == {"a": 1}

    def test_malformed_tool_arguments_degrade_rather_than_raise(self) -> None:
        # A model emitting bad JSON is ordinary, not a protocol violation. The
        # tool gets to reject it on its own terms.
        payload = protocol.parse_response(
            {"output": [{"type": "function_call", "id": "c", "name": "t", "arguments": "{oops"}]}
        )

        assert payload.tool_requests[0].arguments == {"_unparsed": "{oops"}

    def test_content_parts_are_flattened(self) -> None:
        payload = protocol.parse_response(
            {
                "output": [
                    {
                        "type": "message",
                        "content": [{"text": "one "}, {"text": "two"}],
                    }
                ]
            }
        )

        assert payload.text == "one two"

    def test_an_error_object_is_surfaced(self) -> None:
        payload = protocol.parse_response(
            {"status": "failed", "error": {"message": "provider exploded"}}
        )

        assert payload.status == "failed"
        assert payload.error == "provider exploded"

    def test_an_empty_body_is_not_a_crash(self) -> None:
        payload = protocol.parse_response({})

        assert payload.text == ""
        assert payload.tool_requests == ()


class TestStreamParsing:
    def test_it_reads_deltas_in_order(self) -> None:
        lines = sse(
            ("response.created", {"type": "response.created"}),
            ("response.output_text.delta", {"delta": "Hello "}),
            ("response.output_text.delta", {"delta": "world"}),
            ("response.completed", {"response": {"id": "r1", "status": "completed"}}),
        )

        frames = list(protocol.parse_sse_lines(iter(lines)))
        deltas = [protocol.delta_text(f) for f in frames if f.event == protocol.EVENT_TEXT_DELTA]

        assert deltas == ["Hello ", "world"]

    def test_it_stops_at_the_done_sentinel(self) -> None:
        lines = sse(("response.output_text.delta", {"delta": "kept"}))
        lines += ["event: response.output_text.delta", 'data: {"delta": "after done"}', ""]

        frames = list(protocol.parse_sse_lines(iter(lines)))

        assert len(frames) == 1

    def test_keepalive_comments_are_ignored(self) -> None:
        lines = [":", ": keepalive", *sse(("response.output_text.delta", {"delta": "x"}))]

        frames = list(protocol.parse_sse_lines(iter(lines)))

        assert len(frames) == 1

    def test_an_unparseable_data_line_does_not_kill_the_stream(self) -> None:
        lines = [
            "event: response.output_text.delta",
            "data: {not json",
            "",
            *sse(("response.output_text.delta", {"delta": "survived"})),
        ]

        frames = list(protocol.parse_sse_lines(iter(lines)))

        assert [protocol.delta_text(f) for f in frames] == ["survived"]

    def test_a_completed_frame_carries_the_final_response(self) -> None:
        lines = sse(
            (
                "response.completed",
                {
                    "response": {
                        "id": "r9",
                        "status": "completed",
                        "usage": {"input_tokens": 3, "output_tokens": 4},
                    }
                },
            )
        )

        frame = next(iter(protocol.parse_sse_lines(iter(lines))))
        payload = protocol.completed_payload(frame)

        assert payload.response_id == "r9"
        assert payload.output_tokens == 4

    def test_a_finished_output_item_yields_a_tool_request(self) -> None:
        lines = sse(
            (
                "response.output_item.done",
                {
                    "item": {
                        "type": "function_call",
                        "id": "call_3",
                        "name": "current_time",
                        "arguments": "{}",
                    }
                },
            )
        )

        frame = next(iter(protocol.parse_sse_lines(iter(lines))))
        call = protocol.finished_tool_request(frame)

        assert call is not None
        assert call.name == "current_time"

    def test_a_message_item_is_not_mistaken_for_a_tool(self) -> None:
        lines = sse(("response.output_item.done", {"item": {"type": "message"}}))

        frame = next(iter(protocol.parse_sse_lines(iter(lines))))

        assert protocol.finished_tool_request(frame) is None


class TestErrorMapping:
    def test_success_passes_through(self) -> None:
        protocol.raise_for_status(200, "{}")

    def test_400_is_our_bug_and_must_not_be_retried(self) -> None:
        with pytest.raises(RuntimeProtocolError):
            protocol.raise_for_status(400, '{"error": {"message": "bad field"}}')

    def test_401_names_the_setting_to_check(self) -> None:
        with pytest.raises(RuntimeUnavailable, match="OPENCLAW_GATEWAY_TOKEN"):
            protocol.raise_for_status(401, '{"error": {"message": "nope"}}')

    def test_404_explains_that_the_endpoint_is_off_by_default(self) -> None:
        # The single most likely first-run failure, so it gets a real hint
        # rather than "not found".
        with pytest.raises(RuntimeUnavailable, match="disabled by default"):
            protocol.raise_for_status(404, "")

    def test_429_is_retryable_unavailability(self) -> None:
        with pytest.raises(RuntimeUnavailable):
            protocol.raise_for_status(429, "")

    def test_502_is_a_provider_rejection(self) -> None:
        with pytest.raises(RuntimeRejected, match="provider"):
            protocol.raise_for_status(502, '{"error": {"message": "upstream down"}}')

    def test_a_non_json_error_body_still_reports_something(self) -> None:
        with pytest.raises(RuntimeUnavailable, match="gateway blew up"):
            protocol.raise_for_status(503, "gateway blew up")
