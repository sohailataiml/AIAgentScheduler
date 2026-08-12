"""The OpenResponses wire format, as pinned in `README.md`.

Pure translation: dictionaries in, dictionaries out, no I/O and no platform
imports beyond the runtime port. Keeping it separate from the transport is what
lets the whole protocol be tested against captured fixtures without a socket,
and what makes a version bump a diff in one file.

Every field name here was read from
`node_modules/openclaw/docs/gateway/openresponses-http-api.md` at
`openclaw@2026.6.34`. Do not add one from memory.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from yuno.core.errors import (
    RuntimeProtocolError,
    RuntimeRejected,
    RuntimeUnavailable,
)
from yuno.runtimes.base import RuntimeContext, ToolOutcome, ToolSpec

STREAM_DONE = "[DONE]"

# Event names this build emits. Anything outside the set is ignored rather than
# treated as an error: a newer gateway adding an event must not break a turn.
EVENT_CREATED = "response.created"
EVENT_TEXT_DELTA = "response.output_text.delta"
EVENT_OUTPUT_ITEM_DONE = "response.output_item.done"
EVENT_COMPLETED = "response.completed"
EVENT_FAILED = "response.failed"


@dataclass(frozen=True, slots=True)
class ToolRequest:
    """A `function_call` output item the model produced."""

    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ResponsePayload:
    """A parsed non-streaming response, or the tail of a streamed one."""

    response_id: str = ""
    status: str = ""
    text: str = ""
    tool_requests: tuple[ToolRequest, ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0
    error: str = ""


def build_request(
    context: RuntimeContext,
    *,
    instructions: str,
    agent_id: str,
    stream: bool,
    tools: Sequence[ToolSpec] = (),
    tool_outcomes: Sequence[ToolOutcome] = (),
    previous_response_id: str = "",
) -> dict[str, Any]:
    """Build one `POST /v1/responses` body.

    `tool_outcomes` turns this into the second leg of a tool round trip: the
    documented way to return results is a follow-up request carrying
    `function_call_output` items, not a callback.
    """
    body: dict[str, Any] = {
        "model": f"openclaw/{agent_id}" if agent_id else "openclaw",
        "instructions": instructions,
        "input": _build_input(context, tool_outcomes),
        "stream": stream,
    }

    if tools:
        body["tools"] = [_tool_definition(tool) for tool in tools]
        body["tool_choice"] = "auto"

    # Best-effort on this build, and ignored outright by the Codex backend. Sent
    # anyway because a provider that does honour them should.
    if context.model.temperature is not None:
        body["temperature"] = context.model.temperature
    if context.budget.max_output_tokens:
        body["max_output_tokens"] = context.budget.max_output_tokens

    # A stable session key per conversation, so OpenClaw's own session routing
    # lines up with Yuno's threads instead of cutting across them.
    if context.conversation_id:
        body["user"] = context.conversation_id
    if previous_response_id:
        body["previous_response_id"] = previous_response_id
    return body


def _build_input(
    context: RuntimeContext, tool_outcomes: Sequence[ToolOutcome]
) -> list[dict[str, Any]]:
    """Item-based input: history, then the current message or tool results.

    The docs are specific that the most recent `user` **or `function_call_output`**
    item is the current message, so on a tool round trip the outcomes must come
    last and the original prompt must not be repeated after them.
    """
    items: list[dict[str, Any]] = []

    for message in context.history:
        role = "assistant" if message.role == "agent" else message.role
        if role not in ("user", "assistant", "system", "developer"):
            continue
        items.append({"type": "message", "role": role, "content": message.content})

    if not items:
        items.append({"type": "message", "role": "user", "content": context.input_text})

    for outcome in tool_outcomes:
        items.append(
            {
                "type": "function_call_output",
                "call_id": outcome.call_id,
                "output": json.dumps(
                    outcome.result if outcome.ok else {"error": outcome.error},
                    default=str,
                ),
            }
        )
    return items


def _tool_definition(tool: ToolSpec) -> dict[str, Any]:
    definition: dict[str, Any] = {"type": "function", "name": tool.name}
    if tool.description:
        definition["description"] = tool.description
    if tool.parameters_schema:
        definition["parameters"] = tool.parameters_schema
    return definition


# --- responses ------------------------------------------------------------


def parse_response(payload: dict[str, Any]) -> ResponsePayload:
    """Parse a non-streaming response body."""
    if not isinstance(payload, dict):  # pragma: no cover - defensive
        raise RuntimeProtocolError("the gateway returned a non-object response")

    output = payload.get("output")
    text_parts: list[str] = []
    requests: list[ToolRequest] = []
    for item in output if isinstance(output, list) else []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "function_call":
            requests.append(_tool_request(item))
        elif item.get("type") == "message":
            text_parts.append(_content_text(item.get("content")))

    usage = payload.get("usage")
    usage = usage if isinstance(usage, dict) else {}

    error = payload.get("error")
    message = ""
    if isinstance(error, dict):
        message = str(error.get("message", ""))

    return ResponsePayload(
        response_id=str(payload.get("id", "")),
        status=str(payload.get("status", "")),
        text="".join(text_parts),
        tool_requests=tuple(requests),
        input_tokens=_as_int(usage.get("input_tokens")),
        output_tokens=_as_int(usage.get("output_tokens")),
        error=message,
    )


def _tool_request(item: dict[str, Any]) -> ToolRequest:
    """Read one `function_call` item.

    `arguments` is a JSON-encoded *string* on the wire. A model that emits
    malformed JSON is a normal occurrence, not a protocol violation, so it
    degrades to an empty argument set the tool can reject on its own terms.
    """
    raw = item.get("arguments")
    arguments: dict[str, Any] = {}
    if isinstance(raw, dict):
        arguments = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError:
            arguments = {"_unparsed": raw}
        else:
            arguments = decoded if isinstance(decoded, dict) else {"value": decoded}

    return ToolRequest(
        call_id=str(item.get("call_id") or item.get("id") or ""),
        name=str(item.get("name", "")),
        arguments=arguments,
    )


def _content_text(content: Any) -> str:
    """Flatten a content field that may be a string or a list of parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                parts.append(str(part.get("text", "")))
        return "".join(parts)
    return ""


# --- streaming ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StreamFrame:
    event: str
    data: dict[str, Any]


def parse_sse_lines(lines: Iterator[str]) -> Iterator[StreamFrame]:
    """Turn raw SSE lines into frames.

    The gateway sends `event: <type>` then `data: <json>` then a blank line, and
    ends with a literal `data: [DONE]`. Frames whose data is not valid JSON are
    skipped rather than fatal - a keepalive or comment must not kill a turn.
    """
    event = ""
    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line:
            continue
        if line.startswith(":"):
            continue  # SSE comment / keepalive
        if line.startswith("event:"):
            event = line[len("event:") :].strip()
            continue
        if not line.startswith("data:"):
            continue

        payload = line[len("data:") :].strip()
        if payload == STREAM_DONE:
            return
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            yield StreamFrame(event=event or str(data.get("type", "")), data=data)
        event = ""


def delta_text(frame: StreamFrame) -> str:
    """The text carried by a `response.output_text.delta` frame."""
    delta = frame.data.get("delta")
    if isinstance(delta, str):
        return delta
    if isinstance(delta, dict):
        return str(delta.get("text", ""))
    return ""


def completed_payload(frame: StreamFrame) -> ResponsePayload:
    """Parse the `response` object carried by a terminal frame."""
    response = frame.data.get("response")
    if isinstance(response, dict):
        return parse_response(response)
    return parse_response(frame.data)


def finished_tool_request(frame: StreamFrame) -> ToolRequest | None:
    """A `function_call` completed by a `response.output_item.done` frame."""
    item = frame.data.get("item")
    if isinstance(item, dict) and item.get("type") == "function_call":
        return _tool_request(item)
    return None


# --- errors ---------------------------------------------------------------


def raise_for_status(status: int, body: str) -> None:
    """Translate an HTTP failure into one of the four runtime errors.

    The mapping is deliberate rather than mechanical: a 400 is *our* bug and must
    never be retried, whereas a 502 is the provider's and may succeed later. See
    the table in `README.md`.
    """
    if status < 400:
        return

    detail = _error_message(body) or f"the gateway returned HTTP {status}"

    if status == 400:
        raise RuntimeProtocolError(f"OpenClaw rejected the request body: {detail}")
    if status == 401:
        raise RuntimeUnavailable(
            "OpenClaw rejected the gateway token. Check OPENCLAW_GATEWAY_TOKEN "
            f"against the gateway's auth mode: {detail}"
        )
    if status == 403:
        raise RuntimeUnavailable(f"The gateway token lacks operator scope: {detail}")
    if status == 404:
        raise RuntimeUnavailable(
            "The gateway has no /v1/responses endpoint. It is disabled by default; "
            "set gateway.http.endpoints.responses.enabled = true in openclaw.json."
        )
    if status == 405:
        raise RuntimeProtocolError(f"Wrong method for the OpenClaw endpoint: {detail}")
    if status == 429:
        raise RuntimeUnavailable(f"OpenClaw is rate limiting this client: {detail}")
    if status == 502:
        raise RuntimeRejected(f"The OpenClaw provider failed this turn: {detail}")
    if status >= 500:
        raise RuntimeUnavailable(f"OpenClaw gateway error {status}: {detail}")
    raise RuntimeProtocolError(f"Unexpected OpenClaw response {status}: {detail}")


def _error_message(body: str) -> str:
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return body[:200].strip()
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            return str(error.get("message", ""))[:400]
    return body[:200].strip()


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


__all__ = [
    "EVENT_COMPLETED",
    "EVENT_CREATED",
    "EVENT_FAILED",
    "EVENT_OUTPUT_ITEM_DONE",
    "EVENT_TEXT_DELTA",
    "STREAM_DONE",
    "ResponsePayload",
    "StreamFrame",
    "ToolRequest",
    "build_request",
    "completed_payload",
    "delta_text",
    "finished_tool_request",
    "parse_response",
    "parse_sse_lines",
    "raise_for_status",
]
