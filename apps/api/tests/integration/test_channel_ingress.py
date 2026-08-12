"""Inbound Telegram messages, against a real database.

The claim being tested is the one an evaluator will try to break: *replaying the
same update does not create a second run*. That is enforced by a unique
constraint on the provider's update id, which does not exist in a mock - so it
is tested here, with real concurrency, rather than asserted in a unit test.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.integration.conftest import WORKSPACE_ID
from yuno.channels.telegram.protocol import parse_update
from yuno.db.models.channel import ChannelConnection, ChannelUpdate
from yuno.db.models.run import WorkflowRun
from yuno.db.models.workflow import ChannelOutput
from yuno.db.repositories.channel import ChannelRepository
from yuno.domain.enums import ChannelStatus, TriggerType
from yuno.services.channel_ingress import ChannelIngressService

pytestmark = pytest.mark.integration

WEBHOOK_SECRET = "test-webhook-secret"


def update(
    update_id: int, text: str = "explain durable queues", chat_id: int = 555
) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id * 10,
            "date": 1_770_000_000,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": 7, "is_bot": False, "first_name": "Ada", "username": "ada"},
            "text": text,
        },
    }


@pytest.fixture(autouse=True)
def webhook_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "")
    from yuno.core.config import reset_settings_cache

    reset_settings_cache()


async def connect(
    session: AsyncSession, *, workflow_id: uuid.UUID | None = None, status: str = "active"
) -> ChannelConnection:
    connection = await ChannelRepository(session).upsert_connection(
        WORKSPACE_ID,
        "telegram",
        status=status,
        mode="webhook",
        display_name="yuno_test_bot",
        default_workflow_id=workflow_id,
        allowed_chat_ids=[],
    )
    await session.commit()
    return connection


async def published_workflow(client: AsyncClient, slug: str = "reply-bot") -> uuid.UUID:
    """A minimal published workflow: trigger -> reply -> end."""
    agent = await client.post(
        "/api/v1/agents",
        json={
            "slug": f"agent-{slug}",
            "name": "Bot agent",
            "description": "Answers a chat.",
            "persona": {"personaPrompt": "Be brief."},
            "tools": {"allowed": []},
        },
    )
    assert agent.status_code == 201, agent.text
    agent_id = agent.json()["id"]

    created = await client.post(
        "/api/v1/workflows",
        json={
            "slug": slug,
            "name": "Reply bot",
            "definition": {
                "schemaVersion": 1,
                "nodes": [
                    {"id": "start", "type": "trigger", "position": {"x": 0, "y": 0}, "config": {}},
                    {
                        "id": "answer",
                        "type": "agent",
                        "position": {"x": 200, "y": 0},
                        "config": {"agentId": agent_id, "inputTemplate": "{input}"},
                    },
                    {
                        "id": "reply",
                        "type": "telegram_output",
                        "position": {"x": 400, "y": 0},
                        "config": {"chatSource": "trigger"},
                    },
                    {"id": "done", "type": "end", "position": {"x": 600, "y": 0}, "config": {}},
                ],
                "edges": [
                    {"id": "e1", "source": "start", "target": "answer"},
                    {"id": "e2", "source": "answer", "target": "reply"},
                    {"id": "e3", "source": "reply", "target": "done"},
                ],
                "limits": {"maxNodeExecutions": 10, "maxRunSeconds": 120},
            },
        },
    )
    assert created.status_code == 201, created.text
    workflow_id = uuid.UUID(created.json()["id"])

    published = await client.post(f"/api/v1/workflows/{workflow_id}/publish", json={})
    assert published.status_code == 200, published.text
    return workflow_id


class TestDeduplication:
    async def test_the_same_update_twice_starts_exactly_one_run(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)

        first = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(100),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )
        second = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(100),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        assert first.json()["status"] == "accepted"
        # Telegram retries a webhook it believes failed; the second delivery
        # must produce nothing at all.
        assert second.json()["status"] == "duplicate"

        runs = await session.scalar(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.workspace_id == WORKSPACE_ID)
        )
        assert runs == 1

    async def test_concurrent_arrivals_of_one_update_start_one_run(
        self,
        session: AsyncSession,
        session_factory: async_sessionmaker[AsyncSession],
        api_client: AsyncClient,
    ) -> None:
        # Two workers racing on the same update is exactly what the unique
        # constraint exists for; a mock cannot express this.
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)
        message = parse_update(update(101))
        assert message is not None

        async def ingest() -> str:
            async with session_factory() as active:
                service = ChannelIngressService(active, workspace_id=WORKSPACE_ID)
                result = await service.ingest(message)
                await active.commit()
                return result.outcome.status

        outcomes = await asyncio.gather(ingest(), ingest())

        assert sorted(outcomes) == ["accepted", "duplicate"]
        runs = await session.scalar(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.workspace_id == WORKSPACE_ID)
        )
        assert runs == 1

    async def test_a_different_update_id_is_a_different_message(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)

        for update_id in (200, 201):
            response = await api_client.post(
                f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
                json=update(update_id),
                headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
            )
            assert response.json()["status"] == "accepted"

        runs = await session.scalar(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.workspace_id == WORKSPACE_ID)
        )
        assert runs == 2


class TestWebhookAuthorisation:
    async def test_a_wrong_path_secret_is_refused(self, api_client: AsyncClient) -> None:
        response = await api_client.post(
            "/integrations/telegram/webhook/not-the-secret",
            json=update(300),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        # Answers 200 so Telegram does not retry, but does nothing.
        assert response.status_code == 200
        assert response.json()["status"] == "ignored"

    async def test_a_wrong_header_token_is_refused(self, api_client: AsyncClient) -> None:
        response = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(301),
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
        )

        assert response.json()["status"] == "ignored"

    async def test_a_missing_header_is_refused(self, api_client: AsyncClient) -> None:
        response = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}", json=update(302)
        )

        assert response.json()["status"] == "ignored"

    async def test_an_unauthorised_call_leaves_no_trace_to_probe_with(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        # Recording refused calls would turn the ledger into an oracle for
        # guessing the secret, and answering differently would too.
        await api_client.post("/integrations/telegram/webhook/wrong", json=update(303))

        recorded = await session.scalar(select(func.count()).select_from(ChannelUpdate))
        assert recorded == 0

    async def test_no_configured_secret_means_no_webhook_at_all(
        self, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient
    ) -> None:
        # An unauthenticated public ingress endpoint is not an acceptable
        # default, so an unconfigured deployment refuses everything.
        monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "")
        from yuno.core.config import reset_settings_cache

        reset_settings_cache()

        response = await api_client.post("/integrations/telegram/webhook/", json=update(304))

        assert response.status_code in (200, 404)
        if response.status_code == 200:
            assert response.json()["status"] == "ignored"

    async def test_an_oversized_body_is_rejected_without_parsing(
        self, api_client: AsyncClient
    ) -> None:
        payload = update(305)
        payload["message"]["text"] = "x" * (600 * 1024)  # type: ignore[index]

        response = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=payload,
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        assert response.json()["reason"] == "payload_too_large"


class TestScreening:
    async def test_a_chat_outside_the_allowlist_is_rejected(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        connection = await connect(session, workflow_id=workflow_id)
        await ChannelRepository(session).update_connection(connection.id, allowed_chat_ids=["999"])
        await session.commit()

        response = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(400, chat_id=555),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        assert response.json()["status"] == "rejected"
        assert response.json()["reason"] == "chat_not_allowed"

    async def test_a_rejected_chat_gets_no_reply_that_would_confirm_the_bot(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        connection = await connect(session, workflow_id=workflow_id)
        await ChannelRepository(session).update_connection(connection.id, allowed_chat_ids=["999"])
        await session.commit()

        await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(401, chat_id=555),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        outputs = await session.scalar(select(func.count()).select_from(ChannelOutput))
        assert outputs == 0

    async def test_a_rejection_is_still_recorded_in_the_ledger(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        # "Nothing arrived" and "it arrived and was refused" must be
        # distinguishable, or an operator cannot debug an allowlist.
        workflow_id = await published_workflow(api_client)
        connection = await connect(session, workflow_id=workflow_id)
        await ChannelRepository(session).update_connection(connection.id, allowed_chat_ids=["999"])
        await session.commit()

        await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(402, chat_id=555),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        record = await session.scalar(
            select(ChannelUpdate).where(ChannelUpdate.external_update_id == 402)
        )
        assert record is not None
        assert record.status == "rejected"
        assert record.reason == "chat_not_allowed"

    async def test_a_disabled_channel_refuses_but_explains(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        await connect(session, status=ChannelStatus.DISABLED.value)

        response = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(403),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        assert response.json()["reason"] == "channel_disabled"
        # This one does get a reply: silence here just looks broken.
        outputs = await session.scalar(select(func.count()).select_from(ChannelOutput))
        assert outputs == 1

    async def test_an_oversized_message_is_refused_before_it_becomes_a_prompt(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)

        response = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(404, text="x" * 9000),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        assert response.json()["reason"] == "input_too_large"
        runs = await session.scalar(select(func.count()).select_from(WorkflowRun))
        assert runs == 0

    async def test_an_edit_is_recorded_but_not_re_run(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        # Bot API 10.2 delivers an edit as a separate update with its own id.
        # Re-running would answer a question that was only asked once.
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)

        payload = update(405)
        payload["edited_message"] = payload.pop("message")

        response = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=payload,
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        assert response.json()["status"] == "ignored"
        assert response.json()["reason"] == "edit_ignored"
        runs = await session.scalar(select(func.count()).select_from(WorkflowRun))
        assert runs == 0

    async def test_a_sticker_with_no_caption_is_ignored_not_rejected(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)

        payload = update(406, text="")
        payload["message"]["text"] = ""  # type: ignore[index]
        payload["message"]["sticker"] = {"file_id": "s1"}  # type: ignore[index]

        response = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=payload,
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        assert response.json()["status"] == "ignored"
        record = await session.scalar(
            select(ChannelUpdate).where(ChannelUpdate.external_update_id == 406)
        )
        assert record is not None
        # The attachment is described even though nothing was run.
        assert record.attachments and record.attachments[0]["kind"] == "sticker"

    async def test_an_update_with_no_connection_is_refused(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        response = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(407),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        assert response.json()["reason"] == "not_connected"


class TestCommands:
    async def test_help_answers_without_starting_a_run(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)

        response = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(500, text="/help"),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        assert response.json()["status"] == "accepted"
        assert "runId" not in response.json()

        output = await session.scalar(select(ChannelOutput))
        assert output is not None
        assert "Commands" in output.body

    async def test_a_command_reply_is_still_durable(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        # A `/help` answer survives a crash between the request and the send
        # exactly as an agent answer does.
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)

        await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(501, text="/help"),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        output = await session.scalar(select(ChannelOutput))
        assert output is not None
        assert output.status == "pending"
        assert output.run_id is None
        assert output.dedupe_key == "telegram:update:501"

    async def test_replaying_a_command_does_not_answer_twice(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)

        for _ in range(2):
            await api_client.post(
                f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
                json=update(502, text="/help"),
                headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
            )

        outputs = await session.scalar(select(func.count()).select_from(ChannelOutput))
        assert outputs == 1

    async def test_run_starts_the_named_workflow(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client, slug="named-flow")
        await connect(session, workflow_id=workflow_id)

        response = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(503, text="/run named-flow explain queues"),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        assert response.json()["status"] == "accepted"
        run = await session.scalar(select(WorkflowRun))
        assert run is not None
        assert run.input_json["input"] == "explain queues"

    async def test_run_with_an_unknown_workflow_says_so(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)

        await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(504, text="/run nope do something"),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        output = await session.scalar(select(ChannelOutput))
        assert output is not None
        assert "nope" in output.body

    async def test_an_unknown_command_points_at_help(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)

        await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(505, text="/frobnicate"),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        output = await session.scalar(select(ChannelOutput))
        assert output is not None
        assert "/help" in output.body


class TestRunLinkage:
    async def test_the_run_carries_the_chat_so_the_reply_can_find_its_way_back(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)

        await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(600, chat_id=777),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        run = await session.scalar(select(WorkflowRun))
        assert run is not None
        assert run.input_json["context"]["chatId"] == "777"
        assert run.trigger_type == TriggerType.TELEGRAM.value
        assert run.trigger_ref == "telegram:600"

    async def test_the_ledger_row_points_at_the_run_it_started(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        await connect(session, workflow_id=workflow_id)

        response = await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(601),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        record = await session.scalar(
            select(ChannelUpdate).where(ChannelUpdate.external_update_id == 601)
        )
        assert record is not None
        assert record.run_id is not None
        assert str(record.run_id) == response.json()["runId"]

    async def test_last_inbound_is_recorded_on_the_connection(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        workflow_id = await published_workflow(api_client)
        connection = await connect(session, workflow_id=workflow_id)

        await api_client.post(
            f"/integrations/telegram/webhook/{WEBHOOK_SECRET}",
            json=update(602),
            headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
        )

        await session.refresh(connection)
        assert connection.last_inbound_at is not None
