"""Durable messaging: the outbox, delivery, dead-lettering, and replay.

These run against a real PostgreSQL because everything being proven here -
conditional transitions, unique constraints, lease expiry - only exists in the
database. A mock would let all of it pass while none of it worked.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from yuno.core.config import Settings
from yuno.core.ids import new_id
from yuno.db.models.messaging import AgentMessage, DeadLetter, OutboxMessage
from yuno.db.models.run import WorkflowRun
from yuno.db.repositories.messaging import MessagingRepository
from yuno.domain import event_types
from yuno.domain.enums import AgentStatus, MessageStatus, OutboxStatus, TriggerType
from yuno.runtimes.fake import FakeRuntimeAdapter
from yuno.services.delivery import DeliveryService
from yuno.services.execution import ExecutionService

pytestmark = pytest.mark.integration


async def create_agent(client: AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/api/v1/agents", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def create_pair(
    client: AsyncClient, agent_payload: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """A sender and a recipient, so a message has somewhere to go."""
    sender = await create_agent(client, agent_payload)
    recipient = await create_agent(client, {**agent_payload, "slug": "editor", "name": "Editor"})
    return sender, recipient


async def start_turn_replying_to(
    client: AsyncClient, agent_id: str, recipient_slug: str, text: str = "Draft the brief"
) -> dict[str, Any]:
    """A test turn whose context asks the fake runtime to message someone."""
    response = await client.post(
        f"/api/v1/agents/{agent_id}/test-turn",
        json={"input": text, "context": {"replyTo": recipient_slug}},
    )
    assert response.status_code == 202, response.text
    return response.json()


async def run_node(settings: Settings, node_id: str) -> str:
    return await ExecutionService(settings, FakeRuntimeAdapter()).execute(uuid.UUID(node_id))


async def outbox_of(session: AsyncSession, message_id: uuid.UUID) -> OutboxMessage:
    entry = await MessagingRepository(session).get_outbox_for_message(message_id)
    assert entry is not None
    return entry


async def only_message(session: AsyncSession) -> AgentMessage:
    messages = list(await session.scalars(select(AgentMessage)))
    assert len(messages) == 1, f"expected exactly one message, found {len(messages)}"
    return messages[0]


class TestOutbox:
    async def test_a_turn_that_sends_a_message_writes_it_durably(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        sender, recipient = await create_pair(api_client, agent_payload)
        turn = await start_turn_replying_to(api_client, sender["id"], "editor")

        assert await run_node(integration_settings, turn["runNodeId"]) == "succeeded"

        message = await only_message(session)
        assert message.to_agent_id == uuid.UUID(recipient["id"])
        assert message.from_agent_id == uuid.UUID(sender["id"])
        assert message.status == MessageStatus.PENDING.value
        entry = await outbox_of(session, message.id)
        assert entry.status == OutboxStatus.PENDING.value
        assert entry.attempt == 0

    async def test_no_message_exists_when_the_turn_failed(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        # The whole point of writing the message in the settle transaction: a
        # turn that never succeeded cannot leave a message behind.
        await create_pair(api_client, agent_payload)
        sender = (await api_client.get("/api/v1/agents")).json()["items"][0]
        turn = await start_turn_replying_to(
            api_client, sender["id"], "editor", text="[[fail]] do not finish"
        )

        await run_node(integration_settings, turn["runNodeId"])

        assert await session.scalar(select(func.count()).select_from(AgentMessage)) == 0

    async def test_re_executing_the_same_node_does_not_send_twice(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        sender, _ = await create_pair(api_client, agent_payload)
        turn = await start_turn_replying_to(api_client, sender["id"], "editor")

        assert await run_node(integration_settings, turn["runNodeId"]) == "succeeded"
        # A redelivered job. The node is terminal so the claim matches nothing;
        # even if it did, the dedupe key would stop a second message.
        assert await run_node(integration_settings, turn["runNodeId"]) == "skipped"

        assert await session.scalar(select(func.count()).select_from(AgentMessage)) == 1

    async def test_a_disallowed_recipient_is_refused_and_recorded(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        narrowed = {
            **agent_payload,
            "guardrails": {"allowedMessageRecipients": ["someone-else"]},
        }
        sender = await create_agent(api_client, narrowed)
        await create_agent(api_client, {**agent_payload, "slug": "editor", "name": "Editor"})

        turn = await start_turn_replying_to(api_client, sender["id"], "editor")
        assert await run_node(integration_settings, turn["runNodeId"]) == "succeeded"

        assert await session.scalar(select(func.count()).select_from(AgentMessage)) == 0
        decisions = (await api_client.get("/api/v1/guardrail-decisions")).json()
        assert decisions["total"] == 1
        assert decisions["items"][0]["rule"] == "recipient_not_allowed"

    async def test_the_dedupe_key_is_unique_per_workspace(
        self, session: AsyncSession, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        _, recipient = await create_pair(api_client, agent_payload)
        repository = MessagingRepository(session)

        def build() -> AgentMessage:
            return AgentMessage(
                id=new_id(),
                workspace_id=uuid.UUID("00000000-0000-0000-0000-0000000000ff"),
                to_agent_id=uuid.UUID(recipient["id"]),
                message_type="task",
                subject="Same key",
                payload_json={},
                status=MessageStatus.PENDING.value,
                dedupe_key="exec:fixed:editor:0",
                correlation_id="c1",
            )

        assert await repository.insert_message(build()) is not None
        # The second insert loses to the unique constraint rather than raising.
        assert await repository.insert_message(build()) is None
        await session.rollback()


class TestDelivery:
    async def test_delivery_starts_a_run_for_the_recipient(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        sender, recipient = await create_pair(api_client, agent_payload)
        turn = await start_turn_replying_to(api_client, sender["id"], "editor")
        await run_node(integration_settings, turn["runNodeId"])

        message = await only_message(session)
        entry = await outbox_of(session, message.id)

        service = DeliveryService(session, lease_owner=new_id(), lease_seconds=30)
        outcome = await service.attempt(entry.id)
        await session.commit()

        assert outcome.status == "delivered"
        assert outcome.run_id is not None
        run = await session.get(WorkflowRun, outcome.run_id)
        assert run is not None
        assert run.agent_id == uuid.UUID(recipient["id"])
        assert run.trigger_type == TriggerType.MESSAGE.value
        assert run.trigger_ref == f"message:{message.id}"

    async def test_a_second_delivery_attempt_creates_no_second_run(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        sender, _ = await create_pair(api_client, agent_payload)
        turn = await start_turn_replying_to(api_client, sender["id"], "editor")
        await run_node(integration_settings, turn["runNodeId"])
        message = await only_message(session)
        entry = await outbox_of(session, message.id)

        async with session_factory() as first:
            assert (
                await DeliveryService(first, lease_owner=new_id(), lease_seconds=30).attempt(
                    entry.id
                )
            ).status == "delivered"
            await first.commit()

        async with session_factory() as second:
            outcome = await DeliveryService(second, lease_owner=new_id(), lease_seconds=30).attempt(
                entry.id
            )
            await second.commit()

        # The outbox entry is terminal, so the second attempt never even claims.
        assert outcome.status == "skipped"
        delivered = await session.scalar(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.trigger_type == TriggerType.MESSAGE.value)
        )
        assert delivered == 1

    async def test_concurrent_delivery_of_the_same_message_produces_one_run(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        sender, _ = await create_pair(api_client, agent_payload)
        turn = await start_turn_replying_to(api_client, sender["id"], "editor")
        await run_node(integration_settings, turn["runNodeId"])
        message = await only_message(session)
        entry = await outbox_of(session, message.id)

        async def deliver() -> str:
            async with session_factory() as own:
                outcome = await DeliveryService(
                    own, lease_owner=new_id(), lease_seconds=30
                ).attempt(entry.id)
                await own.commit()
                return outcome.status

        results = await asyncio.gather(deliver(), deliver(), deliver())

        assert results.count("delivered") == 1
        runs = await session.scalar(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.trigger_type == TriggerType.MESSAGE.value)
        )
        assert runs == 1

    async def test_an_inactive_recipient_is_retried_with_backoff(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        sender, recipient = await create_pair(api_client, agent_payload)
        turn = await start_turn_replying_to(api_client, sender["id"], "editor")
        await run_node(integration_settings, turn["runNodeId"])
        message = await only_message(session)
        entry = await outbox_of(session, message.id)

        disabled = await api_client.patch(
            f"/api/v1/agents/{recipient['id']}", json={"status": AgentStatus.DISABLED.value}
        )
        assert disabled.status_code == 200, disabled.text

        outcome = await DeliveryService(session, lease_owner=new_id(), lease_seconds=30).attempt(
            entry.id
        )
        await session.commit()
        await session.refresh(entry)

        assert outcome.status == "retry"
        assert entry.status == OutboxStatus.RETRY_WAIT.value
        assert entry.attempt == 1
        assert entry.available_at > datetime.now(UTC)

    async def test_attempts_are_exhausted_into_a_dead_letter(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        sender, recipient = await create_pair(api_client, agent_payload)
        turn = await start_turn_replying_to(api_client, sender["id"], "editor")
        await run_node(integration_settings, turn["runNodeId"])
        message = await only_message(session)
        entry = await outbox_of(session, message.id)
        await api_client.patch(
            f"/api/v1/agents/{recipient['id']}", json={"status": AgentStatus.DISABLED.value}
        )

        outcome = "retry"
        for _ in range(entry.max_attempts + 1):
            # Availability is honoured, so the backoff is stepped over rather
            # than slept through; the attempt counter is what is being tested.
            await session.execute(
                update(OutboxMessage)
                .where(OutboxMessage.id == entry.id)
                .values(available_at=datetime.now(UTC) - timedelta(seconds=1))
            )
            outcome = (
                await DeliveryService(session, lease_owner=new_id(), lease_seconds=30).attempt(
                    entry.id
                )
            ).status
            await session.commit()
            if outcome == "dead_letter":
                break

        assert outcome == "dead_letter"
        await session.refresh(message)
        assert message.status == MessageStatus.DEAD_LETTER.value
        dead = await session.scalar(select(DeadLetter).where(DeadLetter.message_id == message.id))
        assert dead is not None
        assert dead.reason == "recipient_inactive"
        assert dead.attempts == entry.max_attempts

    async def test_an_expired_lease_returns_the_entry_to_pending(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        sender, _ = await create_pair(api_client, agent_payload)
        turn = await start_turn_replying_to(api_client, sender["id"], "editor")
        await run_node(integration_settings, turn["runNodeId"])
        message = await only_message(session)
        entry = await outbox_of(session, message.id)

        repository = MessagingRepository(session)
        # A worker that claimed the entry and then died.
        claimed = await repository.claim_outbox(entry.id, lease_owner=new_id(), lease_seconds=-1)
        assert claimed is not None
        await session.commit()

        reclaimed = await repository.release_expired_outbox_leases()
        await session.commit()
        await session.refresh(entry)

        assert entry.id in reclaimed
        assert entry.status == OutboxStatus.PENDING.value
        # The consumed attempt is not refunded, so a poisonous message still
        # reaches the dead-letter queue instead of looping forever.
        assert entry.attempt == 1


class TestReplay:
    async def test_replaying_a_dead_letter_reopens_the_outbox(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        agent_payload: dict[str, Any],
    ) -> None:
        _, recipient = await create_pair(api_client, agent_payload)
        message, entry, dead = await _dead_letter(session, uuid.UUID(recipient["id"]))

        response = await api_client.post(f"/api/v1/dead-letters/{dead.id}/replay")

        assert response.status_code == 202, response.text
        assert response.json()["replayed"] is True
        await session.refresh(message)
        await session.refresh(entry)
        assert message.status == MessageStatus.PENDING.value
        assert entry.status == OutboxStatus.PENDING.value
        assert entry.attempt == 0

    async def test_replaying_twice_is_refused_the_second_time(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        agent_payload: dict[str, Any],
    ) -> None:
        _, recipient = await create_pair(api_client, agent_payload)
        _, _, dead = await _dead_letter(session, uuid.UUID(recipient["id"]))

        first = await api_client.post(f"/api/v1/dead-letters/{dead.id}/replay")
        second = await api_client.post(f"/api/v1/dead-letters/{dead.id}/replay")

        assert first.json()["replayed"] is True
        assert second.json()["replayed"] is False

    async def test_the_dead_letter_list_hides_replayed_entries_by_default(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        agent_payload: dict[str, Any],
    ) -> None:
        _, recipient = await create_pair(api_client, agent_payload)
        _, _, dead = await _dead_letter(session, uuid.UUID(recipient["id"]))
        await api_client.post(f"/api/v1/dead-letters/{dead.id}/replay")

        default = await api_client.get("/api/v1/dead-letters")
        included = await api_client.get("/api/v1/dead-letters?includeReplayed=true")

        assert default.json()["total"] == 0
        assert included.json()["total"] == 1


class TestMessageApi:
    async def test_messages_are_listable_with_their_delivery_state(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        sender, recipient = await create_pair(api_client, agent_payload)
        turn = await start_turn_replying_to(api_client, sender["id"], "editor")
        await run_node(integration_settings, turn["runNodeId"])

        listed = await api_client.get(f"/api/v1/messages?toAgentId={recipient['id']}")

        assert listed.status_code == 200
        body = listed.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert item["status"] == MessageStatus.PENDING.value
        assert item["delivery"]["status"] == OutboxStatus.PENDING.value
        assert item["delivery"]["attempt"] == 0

    async def test_an_unknown_message_is_a_404(self, api_client: AsyncClient) -> None:
        response = await api_client.get(f"/api/v1/messages/{uuid.uuid4()}")

        assert response.status_code == 404

    async def test_enqueueing_emits_a_durable_event(
        self,
        api_client: AsyncClient,
        session: AsyncSession,
        integration_settings: Settings,
        agent_payload: dict[str, Any],
    ) -> None:
        sender, _ = await create_pair(api_client, agent_payload)
        turn = await start_turn_replying_to(api_client, sender["id"], "editor")
        await run_node(integration_settings, turn["runNodeId"])

        events = (await api_client.get(f"/api/v1/runs/{turn['runId']}/events")).json()
        types = [event["type"] for event in events]

        assert event_types.MESSAGE_ENQUEUED in types


async def _dead_letter(
    session: AsyncSession, recipient_id: uuid.UUID
) -> tuple[AgentMessage, OutboxMessage, DeadLetter]:
    """A message that has already exhausted its attempts."""
    workspace_id = uuid.UUID("00000000-0000-0000-0000-0000000000ff")
    repository = MessagingRepository(session)

    message = await repository.insert_message(
        AgentMessage(
            id=new_id(),
            workspace_id=workspace_id,
            to_agent_id=recipient_id,
            message_type="task",
            subject="Undeliverable",
            payload_json={"text": "nobody home"},
            status=MessageStatus.DEAD_LETTER.value,
            dedupe_key=f"exec:{new_id()}:editor:0",
            correlation_id="c-dead",
            delivery_attempts=5,
        )
    )
    assert message is not None
    entry = await repository.insert_outbox(
        OutboxMessage(
            id=new_id(),
            workspace_id=workspace_id,
            message_id=message.id,
            status=OutboxStatus.DEAD_LETTER.value,
            available_at=datetime.now(UTC),
            attempt=5,
            max_attempts=5,
        )
    )
    assert entry is not None
    dead = await repository.insert_dead_letter(
        DeadLetter(
            id=new_id(),
            workspace_id=workspace_id,
            message_id=message.id,
            reason="recipient_inactive",
            detail="The recipient agent is disabled, not active.",
            payload_snapshot={"subject": "Undeliverable"},
            attempts=5,
            failed_at=datetime.now(UTC),
        )
    )
    assert dead is not None
    await session.commit()
    return message, entry, dead
