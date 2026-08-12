"""Conversation memory, rolling summaries, and the guardrail pipeline.

The memory tests run against a real database because retrieval ordering,
budgets, and the fold-then-delete transaction are all SQL behaviour. The
guardrail tests run end to end because the point of a guardrail is what reaches
the durable row, not what a pure function returned.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.core.config import Settings
from yuno.db.models.memory import Memory
from yuno.db.models.run import RunNode
from yuno.domain import event_types
from yuno.domain.enums import GuardrailDecision, GuardrailStage, MemoryKind, RunNodeStatus
from yuno.domain.policies import MemoryPolicy
from yuno.runtimes.fake import FAKE_LEAKED_SECRET, FakeRuntimeAdapter
from yuno.services.execution import ExecutionService
from yuno.services.memories import MemoryService
from yuno.workers.jobs.memory import KEEP_RECENT_ENTRIES

pytestmark = pytest.mark.integration

CONVERSATION = "thread-alpha"


async def create_agent(client: AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/api/v1/agents", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def turn_in_conversation(
    client: AsyncClient, agent_id: str, text: str, conversation: str = CONVERSATION
) -> dict[str, Any]:
    response = await client.post(
        f"/api/v1/agents/{agent_id}/test-turn",
        json={"input": text, "context": {"conversationId": conversation}},
    )
    assert response.status_code == 202, response.text
    return response.json()


async def run_node(settings: Settings, node_id: str) -> str:
    return await ExecutionService(settings, FakeRuntimeAdapter()).execute(uuid.UUID(node_id))


async def working_entries(session: AsyncSession, agent_id: uuid.UUID) -> list[Memory]:
    rows = await session.scalars(
        select(Memory)
        .where(Memory.agent_id == agent_id, Memory.kind == MemoryKind.WORKING.value)
        .order_by(Memory.created_at)
    )
    return list(rows)


class TestConversationMemory:
    async def test_a_turn_in_a_conversation_records_both_sides(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        turn = await turn_in_conversation(api_client, agent["id"], "What is durability?")

        assert await run_node(integration_settings, turn["runNodeId"]) == "succeeded"

        entries = await working_entries(session, uuid.UUID(agent["id"]))
        assert len(entries) == 2
        assert entries[0].content.startswith("user: ")
        assert entries[1].content.startswith("agent: ")
        assert all(entry.conversation_id == CONVERSATION for entry in entries)

    async def test_a_turn_outside_a_conversation_records_nothing(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        response = await api_client.post(
            f"/api/v1/agents/{agent['id']}/test-turn", json={"input": "Just once"}
        )
        turn = response.json()

        await run_node(integration_settings, turn["runNodeId"])

        assert await working_entries(session, uuid.UUID(agent["id"])) == []

    async def test_a_later_turn_sees_the_earlier_one(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        first = await turn_in_conversation(api_client, agent["id"], "My name is Ada.")
        await run_node(integration_settings, first["runNodeId"])

        selected = await MemoryService(
            session, workspace_id=uuid.UUID("00000000-0000-0000-0000-0000000000ff")
        ).select_for_turn(
            uuid.UUID(agent["id"]),
            policy=memory_policy(),
            conversation_id=CONVERSATION,
        )

        assert any("My name is Ada." in item.content for item in selected)

    async def test_threads_do_not_leak_into_each_other(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        first = await turn_in_conversation(
            api_client, agent["id"], "Alpha secret plan", conversation="thread-a"
        )
        await run_node(integration_settings, first["runNodeId"])

        selected = await MemoryService(
            session, workspace_id=uuid.UUID("00000000-0000-0000-0000-0000000000ff")
        ).select_for_turn(
            uuid.UUID(agent["id"]), policy=memory_policy(), conversation_id="thread-b"
        )

        assert not any("Alpha secret plan" in item.content for item in selected)

    async def test_a_pinned_memory_survives_a_tight_budget(
        self, api_client: AsyncClient, session: AsyncSession, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        await api_client.post(
            f"/api/v1/agents/{agent['id']}/memories",
            json={"content": "Always answer in British English.", "pinned": True},
        )
        for index in range(5):
            await api_client.post(
                f"/api/v1/agents/{agent['id']}/memories",
                json={"content": f"Filler fact {index}", "importance": 90},
            )

        selected = await MemoryService(
            session, workspace_id=uuid.UUID("00000000-0000-0000-0000-0000000000ff")
        ).select_for_turn(uuid.UUID(agent["id"]), policy=memory_policy(max_items=2))

        assert any("British English" in item.content for item in selected)

    async def test_memories_are_filterable_by_conversation(
        self,
        api_client: AsyncClient,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        turn = await turn_in_conversation(api_client, agent["id"], "Filterable")
        await run_node(integration_settings, turn["runNodeId"])

        listed = await api_client.get(
            f"/api/v1/agents/{agent['id']}/memories?conversationId={CONVERSATION}"
        )
        working = await api_client.get(
            f"/api/v1/agents/{agent['id']}/memories?conversationId={CONVERSATION}&kind=working"
        )

        assert listed.status_code == 200
        # Both sides of the turn, plus the memory the runtime asked to keep -
        # a runtime write inside a thread belongs to that thread.
        assert listed.json()["total"] == 3
        assert working.json()["total"] == 2


class TestRollingSummaries:
    async def test_folding_compacts_old_entries_and_keeps_recent_ones(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        agent_id = uuid.UUID(agent["id"])
        for index in range(8):
            turn = await turn_in_conversation(api_client, agent["id"], f"Turn {index}")
            await run_node(integration_settings, turn["runNodeId"])
        before = await working_entries(session, agent_id)
        assert len(before) == 16

        service = MemoryService(
            session, workspace_id=uuid.UUID("00000000-0000-0000-0000-0000000000ff")
        )
        summary = await service.summarise_thread(
            agent_id, CONVERSATION, keep_recent=KEEP_RECENT_ENTRIES, max_chars=2000
        )
        await session.commit()

        assert summary is not None
        after = await working_entries(session, agent_id)
        # Folding is what bounds the thread: the entries are gone, not copied.
        assert len(after) == KEEP_RECENT_ENTRIES
        assert summary.covered_through_sequence == 16 - KEEP_RECENT_ENTRIES
        assert "Turn 0" in summary.summary

    async def test_folding_is_resumable_and_never_double_counts(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        agent_id = uuid.UUID(agent["id"])
        for index in range(8):
            turn = await turn_in_conversation(api_client, agent["id"], f"Turn {index}")
            await run_node(integration_settings, turn["runNodeId"])

        service = MemoryService(
            session, workspace_id=uuid.UUID("00000000-0000-0000-0000-0000000000ff")
        )
        first = await service.summarise_thread(
            agent_id, CONVERSATION, keep_recent=KEEP_RECENT_ENTRIES, max_chars=2000
        )
        await session.commit()
        assert first is not None
        watermark = first.covered_through_sequence

        # A second pass with nothing new to fold must be a no-op.
        second = await service.summarise_thread(
            agent_id, CONVERSATION, keep_recent=KEEP_RECENT_ENTRIES, max_chars=2000
        )
        await session.commit()

        assert second is None
        assert first.covered_through_sequence == watermark

    async def test_the_summary_reaches_the_next_turn(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        agent_id = uuid.UUID(agent["id"])
        for index in range(8):
            turn = await turn_in_conversation(api_client, agent["id"], f"Turn {index}")
            await run_node(integration_settings, turn["runNodeId"])

        service = MemoryService(
            session, workspace_id=uuid.UUID("00000000-0000-0000-0000-0000000000ff")
        )
        await service.summarise_thread(
            agent_id, CONVERSATION, keep_recent=KEEP_RECENT_ENTRIES, max_chars=2000
        )
        await session.commit()

        selected = await service.select_for_turn(
            agent_id, policy=memory_policy(), conversation_id=CONVERSATION
        )

        assert any(item.kind == MemoryKind.SUMMARY.value for item in selected)

    async def test_summaries_are_listable(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        for index in range(8):
            turn = await turn_in_conversation(api_client, agent["id"], f"Turn {index}")
            await run_node(integration_settings, turn["runNodeId"])
        await MemoryService(
            session, workspace_id=uuid.UUID("00000000-0000-0000-0000-0000000000ff")
        ).summarise_thread(
            uuid.UUID(agent["id"]),
            CONVERSATION,
            keep_recent=KEEP_RECENT_ENTRIES,
            max_chars=2000,
        )
        await session.commit()

        listed = await api_client.get("/api/v1/conversation-summaries")

        assert listed.status_code == 200
        body = listed.json()
        assert body["total"] == 1
        assert body["items"][0]["conversationId"] == CONVERSATION


class TestGuardrails:
    async def test_ingress_refuses_oversized_input_and_records_it(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(
            api_client, {**agent_payload, "guardrails": {"maxInputChars": 20}}
        )

        response = await api_client.post(
            f"/api/v1/agents/{agent['id']}/test-turn", json={"input": "x" * 100}
        )

        assert response.status_code == 422
        decisions = (await api_client.get("/api/v1/guardrail-decisions")).json()
        assert decisions["total"] == 1
        record = decisions["items"][0]
        assert record["stage"] == GuardrailStage.INGRESS.value
        assert record["decision"] == GuardrailDecision.BLOCK.value
        assert record["rule"] == "max_input_chars"
        # The rejected content is never stored, only its hash.
        assert "x" * 100 not in str(record)

    async def test_egress_redacts_a_secret_before_it_is_persisted(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        response = await api_client.post(
            f"/api/v1/agents/{agent['id']}/test-turn", json={"input": "[[leak]] tell me"}
        )
        turn = response.json()

        assert await run_node(integration_settings, turn["runNodeId"]) == "succeeded"

        node = await session.get(RunNode, uuid.UUID(turn["runNodeId"]))
        assert node is not None
        assert FAKE_LEAKED_SECRET not in node.output_json["text"]
        assert "[redacted]" in node.output_json["text"]

    async def test_a_redaction_is_recorded_as_a_decision(
        self,
        api_client: AsyncClient,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        turn = (
            await api_client.post(
                f"/api/v1/agents/{agent['id']}/test-turn", json={"input": "[[leak]] tell me"}
            )
        ).json()
        await run_node(integration_settings, turn["runNodeId"])

        decisions = (
            await api_client.get(f"/api/v1/guardrail-decisions?runId={turn['runId']}")
        ).json()

        assert decisions["total"] == 1
        record = decisions["items"][0]
        assert record["stage"] == GuardrailStage.EGRESS.value
        assert record["decision"] == GuardrailDecision.REDACT.value
        assert FAKE_LEAKED_SECRET not in str(record)

    async def test_a_prohibited_pattern_can_block_the_whole_turn(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(
            api_client,
            {
                **agent_payload,
                "guardrails": {
                    "prohibitedOutputPatterns": ["Researcher"],
                    "onProhibitedOutput": "block",
                },
            },
        )
        turn = (
            await api_client.post(
                f"/api/v1/agents/{agent['id']}/test-turn", json={"input": "anything"}
            )
        ).json()

        outcome = await run_node(integration_settings, turn["runNodeId"])

        assert outcome == "failed"
        node = await session.get(RunNode, uuid.UUID(turn["runNodeId"]))
        assert node is not None
        assert node.status == RunNodeStatus.FAILED.value
        assert node.error_code == "guardrail_blocked"

    async def test_a_tool_outside_the_allowlist_is_refused(
        self,
        api_client: AsyncClient,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        turn = (
            await api_client.post(
                f"/api/v1/agents/{agent['id']}/test-turn",
                json={"input": "[[badtool]] please"},
            )
        ).json()

        assert await run_node(integration_settings, turn["runNodeId"]) == "succeeded"

        events = (await api_client.get(f"/api/v1/runs/{turn['runId']}/events")).json()
        blocked = [e for e in events if e["type"] == event_types.GUARDRAIL_BLOCKED]
        assert blocked, "the disallowed tool request should have been blocked"
        assert blocked[0]["payload"]["rule"] == "blocked_tool"

    async def test_a_clean_turn_records_no_decisions(
        self,
        api_client: AsyncClient,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        # Recording every allowed turn would bury the ones that matter.
        agent = await create_agent(api_client, agent_payload)
        turn = (
            await api_client.post(
                f"/api/v1/agents/{agent['id']}/test-turn", json={"input": "ordinary"}
            )
        ).json()
        await run_node(integration_settings, turn["runNodeId"])

        decisions = (await api_client.get("/api/v1/guardrail-decisions")).json()

        assert decisions["total"] == 0


def memory_policy(*, max_items: int = 10) -> MemoryPolicy:
    return MemoryPolicy(enabled=True, max_items=max_items, max_chars=4000, conversation_window=10)
