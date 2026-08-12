"""Runtime interchangeability, through the real execution engine.

The M4 claim is that OpenClaw replaces the fake runtime and *nothing else
changes*. These tests are what make that checkable: the same workflow, the same
API, the same durable rows, executed on each runtime in turn, with the engine,
messaging, memory, and guardrails untouched between them.

The OpenClaw side runs against an in-process gateway double rather than a live
model, because what is under test is the platform's behaviour, not the model's.
A live gateway is covered by the opt-in smoke test.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.core.config import Settings
from yuno.db.models.event import Event
from yuno.db.models.memory import Memory
from yuno.db.models.run import RunNode
from yuno.domain import event_types
from yuno.domain.enums import MemoryKind, RunNodeStatus
from yuno.runtimes.base import AgentRuntime
from yuno.runtimes.fake import FakeRuntimeAdapter
from yuno.runtimes.openclaw.adapter import OpenClawRuntimeAdapter
from yuno.runtimes.openclaw.transport import OpenClawTransport
from yuno.services.execution import ExecutionService

pytestmark = pytest.mark.integration

ANSWER = "Durable queues keep work after a restart."


def _stream(*frames: tuple[str, dict[str, Any]]) -> str:
    body = "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in frames)
    return body + "data: [DONE]\n\n"


def gateway(request: httpx.Request) -> httpx.Response:
    """A gateway double that answers, and calls a tool when offered one.

    It calls the *first offered* tool, the way a model would, rather than a tool
    of its own choosing - otherwise the double would be testing the platform's
    refusal path every time instead of the happy one.
    """
    if request.url.path == "/health":
        return httpx.Response(200, json={"ok": True, "status": "live"})

    body = json.loads(request.content)
    already_toolled = "function_call_output" in json.dumps(body.get("input", ""))
    offered = [tool["name"] for tool in body.get("tools", [])]

    if offered and not already_toolled:
        arguments = (
            '{"expression": "6*7"}' if offered[0] == "calculator" else '{"query": "durability"}'
        )
        return httpx.Response(
            200,
            text=_stream(
                ("response.created", {"type": "response.created"}),
                (
                    "response.output_item.done",
                    {
                        "item": {
                            "type": "function_call",
                            "id": "call_1",
                            "name": offered[0],
                            "arguments": arguments,
                        }
                    },
                ),
                ("response.completed", {"response": {"id": "r1", "status": "completed"}}),
            ),
        )

    return httpx.Response(
        200,
        text=_stream(
            ("response.created", {"type": "response.created"}),
            ("response.output_text.delta", {"delta": ANSWER}),
            (
                "response.completed",
                {
                    "response": {
                        "id": "r2",
                        "status": "completed",
                        "usage": {"input_tokens": 11, "output_tokens": 22},
                    }
                },
            ),
        ),
    )


def openclaw_runtime(handler: Any = None) -> AgentRuntime:
    """The real adapter, wired to the real tool bridge, over a double transport."""
    from yuno.domain.policies import ToolPolicy
    from yuno.runtimes.base import ToolInvoker, TurnRequest
    from yuno.services.tool_bridge import ToolBridge

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler or gateway), base_url="http://gateway:18789"
    )

    def bridge_for(context: TurnRequest) -> ToolInvoker:
        return ToolBridge(
            policy=ToolPolicy(
                allowed=[tool.name for tool in context.tools],
                max_calls_per_turn=context.budget.max_tool_calls,
            ),
            agent_id=uuid.UUID(context.agent_id) if context.agent_id else None,
            workspace_id=(uuid.UUID(context.workspace_id) if context.workspace_id else None),
        )

    return OpenClawRuntimeAdapter(
        OpenClawTransport(base_url="http://gateway:18789", client=client),
        tool_invoker_factory=bridge_for,
    )


async def create_agent(client: AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/api/v1/agents", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def start_turn(
    client: AsyncClient, agent_id: str, text: str = "Explain durability."
) -> dict[str, Any]:
    response = await client.post(
        f"/api/v1/agents/{agent_id}/test-turn",
        json={"input": text, "context": {"conversationId": "switch-thread"}},
    )
    assert response.status_code == 202, response.text
    return response.json()


async def run_on(runtime: AgentRuntime, settings: Settings, node_id: str) -> str:
    return await ExecutionService(settings, runtime).execute(uuid.UUID(node_id))


async def types_for(session: AsyncSession, run_id: str) -> list[str]:
    rows = await session.scalars(
        select(Event.type).where(Event.run_id == uuid.UUID(run_id)).order_by(Event.sequence)
    )
    return list(rows)


class TestBothRuntimesProduceTheSameShape:
    @pytest.mark.parametrize("runtime_name", ["fake", "openclaw"])
    async def test_a_turn_succeeds_on_either_runtime(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
        runtime_name: str,
    ) -> None:
        runtime = FakeRuntimeAdapter() if runtime_name == "fake" else openclaw_runtime()
        agent = await create_agent(api_client, agent_payload)
        turn = await start_turn(api_client, agent["id"])

        outcome = await run_on(runtime, integration_settings, turn["runNodeId"])

        assert outcome == "succeeded"
        node = await session.get(RunNode, uuid.UUID(turn["runNodeId"]))
        assert node is not None
        assert node.status == RunNodeStatus.SUCCEEDED.value
        assert node.output_json["text"]

    @pytest.mark.parametrize("runtime_name", ["fake", "openclaw"])
    async def test_the_same_durable_events_are_emitted(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
        runtime_name: str,
    ) -> None:
        """The engine's own event vocabulary must not depend on the runtime."""
        runtime = FakeRuntimeAdapter() if runtime_name == "fake" else openclaw_runtime()
        agent = await create_agent(api_client, agent_payload)
        turn = await start_turn(api_client, agent["id"])

        await run_on(runtime, integration_settings, turn["runNodeId"])

        types = await types_for(session, turn["runId"])
        for required in (
            event_types.RUN_CREATED,
            event_types.NODE_QUEUED,
            event_types.NODE_STARTED,
            event_types.RUNTIME_STARTED,
            event_types.RUNTIME_DELTA,
            event_types.RUNTIME_COMPLETED,
            event_types.NODE_SUCCEEDED,
            event_types.RUN_SUCCEEDED,
        ):
            assert required in types, f"{runtime_name} did not emit {required}"

    @pytest.mark.parametrize("runtime_name", ["fake", "openclaw"])
    async def test_conversation_memory_is_written_either_way(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
        runtime_name: str,
    ) -> None:
        # Memory is the platform's, so swapping the runtime must not change it.
        runtime = FakeRuntimeAdapter() if runtime_name == "fake" else openclaw_runtime()
        agent = await create_agent(api_client, agent_payload)
        turn = await start_turn(api_client, agent["id"])

        await run_on(runtime, integration_settings, turn["runNodeId"])

        working = list(
            await session.scalars(
                select(Memory).where(
                    Memory.agent_id == uuid.UUID(agent["id"]),
                    Memory.kind == MemoryKind.WORKING.value,
                )
            )
        )
        assert len(working) == 2
        assert working[0].conversation_id == "switch-thread"


class TestOpenClawSpecifics:
    async def test_it_records_which_runtime_and_workspace_produced_the_run(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        turn = await start_turn(api_client, agent["id"])

        await run_on(openclaw_runtime(), integration_settings, turn["runNodeId"])

        events = await api_client.get(f"/api/v1/runs/{turn['runId']}/events")
        compiled = next(e for e in events.json() if e["type"] == event_types.WORKSPACE_COMPILED)
        completed = next(e for e in events.json() if e["type"] == event_types.RUNTIME_COMPLETED)

        assert len(compiled["payload"]["digest"]) == 64
        assert completed["payload"]["runtime"] == "openclaw"
        assert completed["payload"]["providerVersion"] == "2026.6.34"

    async def test_a_tool_call_goes_through_the_platform_bridge(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        """The model asks; the platform decides and executes.

        The gateway double asks for `calculator` with `6*7`. Nothing in the
        runtime can compute that - the answer can only have come from the
        platform's own tool.
        """
        agent = await create_agent(
            api_client, {**agent_payload, "tools": {"allowed": ["calculator"]}}
        )
        turn = await start_turn(api_client, agent["id"])

        await run_on(openclaw_runtime(), integration_settings, turn["runNodeId"])

        events = (await api_client.get(f"/api/v1/runs/{turn['runId']}/events")).json()
        result = next(e for e in events if e["type"] == event_types.TOOL_RESULT)

        assert result["payload"]["tool"] == "calculator"
        assert result["payload"]["ok"] is True

    async def test_a_tool_outside_the_allowlist_is_refused_by_the_platform(
        self,
        api_client: AsyncClient,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        """A runtime asking for a tool it was never offered is refused.

        The offered list and the enforcement are both outside the runtime, so a
        confused or compromised one cannot widen its own reach.
        """
        agent = await create_agent(
            api_client, {**agent_payload, "tools": {"allowed": ["current_time"]}}
        )
        turn = await start_turn(api_client, agent["id"])

        def greedy(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/health":
                return httpx.Response(200, json={"ok": True, "status": "live"})
            body = json.loads(request.content)
            if "function_call_output" in json.dumps(body.get("input", "")):
                return gateway(request)
            return httpx.Response(
                200,
                text=_stream(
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

        await run_on(openclaw_runtime(handler=greedy), integration_settings, turn["runNodeId"])

        events = (await api_client.get(f"/api/v1/runs/{turn['runId']}/events")).json()
        result = next(e for e in events if e["type"] == event_types.TOOL_RESULT)

        assert result["payload"]["ok"] is False

    async def test_the_egress_guardrail_still_applies(
        self,
        api_client: AsyncClient,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        """Guardrails are the platform's and run regardless of runtime."""
        agent = await create_agent(
            api_client,
            {
                **agent_payload,
                # No tools, so the only decision recorded is the egress one.
                "tools": {"allowed": []},
                "guardrails": {
                    "maxOutputChars": 5000,
                    "prohibitedOutputPatterns": ["restart"],
                    "onProhibitedOutput": "redact",
                },
            },
        )
        turn = await start_turn(api_client, agent["id"])

        await run_on(openclaw_runtime(), integration_settings, turn["runNodeId"])

        decisions = (
            await api_client.get(f"/api/v1/guardrail-decisions?runId={turn['runId']}")
        ).json()

        assert decisions["total"] == 1
        assert decisions["items"][0]["decision"] == "redact"
