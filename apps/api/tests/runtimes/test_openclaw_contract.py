"""The OpenClaw adapter against the *shared* runtime contract.

The same `AgentRuntimeContract` the fake runtime satisfies, so both adapters are
held to one set of expectations rather than two. That is what makes swapping
`AGENT_RUNTIME` a safe operation rather than a leap of faith.

The gateway double translates the fake runtime's steering directives into the
HTTP responses a real gateway would produce for those conditions - a 502 for a
provider rejection, a read timeout for a hang, and so on. It is not pretending
to be a model; it is pretending to be the *transport*, which is the only part
the adapter is responsible for getting right.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from tests.runtimes.contract import AgentRuntimeContract
from yuno.runtimes.base import AgentRuntime, ToolCall, ToolOutcome, TurnRequest
from yuno.runtimes.openclaw.adapter import OpenClawRuntimeAdapter
from yuno.runtimes.openclaw.transport import OpenClawTransport

pytestmark = pytest.mark.anyio

ANSWER = "Durable queues keep work after a restart."


def _stream(*frames: tuple[str, dict[str, Any]]) -> str:
    body = "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in frames)
    return body + "data: [DONE]\n\n"


def _answer_frames(text: str, *, with_tool: bool = False) -> str:
    frames: list[tuple[str, dict[str, Any]]] = [("response.created", {"type": "response.created"})]
    if with_tool:
        frames.append(
            (
                "response.output_item.done",
                {
                    "item": {
                        "type": "function_call",
                        "id": "call_1",
                        "name": "memory_search",
                        "arguments": '{"query": "durability"}',
                    }
                },
            )
        )
    else:
        frames.append(("response.output_text.delta", {"delta": text}))
    frames.append(
        (
            "response.completed",
            {
                "response": {
                    "id": "resp_1",
                    "status": "completed",
                    "usage": {"input_tokens": 5, "output_tokens": 7},
                }
            },
        )
    )
    return _stream(*frames)


def gateway(request: httpx.Request) -> httpx.Response:
    """A gateway that reacts to the contract suite's steering directives."""
    if request.url.path == "/health":
        return httpx.Response(200, json={"ok": True, "status": "live"})

    body = json.loads(request.content)
    prompt = json.dumps(body.get("input", ""))
    already_toolled = "function_call_output" in prompt

    if "[[fail]]" in prompt:
        return httpx.Response(502, json={"error": {"message": "provider rejected the turn"}})
    if "[[unavailable]]" in prompt:
        return httpx.Response(503, json={"error": {"message": "gateway is restarting"}})
    if "[[timeout]]" in prompt:
        raise httpx.ReadTimeout("the gateway stopped sending", request=request)
    if "[[garbled]]" in prompt:
        # A 200 whose stream contains no terminal event and no content: the one
        # case where committing anything would be worse than failing.
        return httpx.Response(200, text="event: response.created\ndata: not-json\n\n")

    wants_tool = bool(body.get("tools")) and not already_toolled
    return httpx.Response(200, text=_answer_frames(ANSWER, with_tool=wants_tool))


async def _tool_invoker(_context: TurnRequest, call: ToolCall) -> ToolOutcome:
    return ToolOutcome(
        call_id=call.call_id,
        tool_name=call.tool_name,
        ok=True,
        result={"matches": []},
    )


class TestOpenClawRuntimeContract(AgentRuntimeContract):
    """The OpenClaw adapter must satisfy the shared runtime contract."""

    @pytest.fixture(autouse=True)
    def _anyio_backend(self) -> str:
        return "asyncio"

    def runtime(self) -> AgentRuntime:
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(gateway), base_url="http://gateway:18789"
        )
        return OpenClawRuntimeAdapter(
            OpenClawTransport(base_url="http://gateway:18789", client=client),
            tool_invoker_factory=lambda _ctx: _tool_invoker,
        )
