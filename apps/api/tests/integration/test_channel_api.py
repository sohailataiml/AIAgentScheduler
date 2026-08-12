"""Channel administration, template installation, and the operations snapshot.

These are the endpoints the console is built on, so they are tested through HTTP
rather than against the services: a route that forgets to commit, or a mapper
that drops a field, is invisible from the service layer.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.integration.conftest import WORKSPACE_ID
from yuno.db.models.agent import Agent
from yuno.db.models.channel import ChannelConnection
from yuno.db.models.workflow import ChannelOutput, Workflow
from yuno.domain.enums import ChannelOutputStatus

pytestmark = pytest.mark.integration


async def create_agent(client: AsyncClient, slug: str = "answerer") -> str:
    response = await client.post(
        "/api/v1/agents",
        json={
            "slug": slug,
            "name": slug.title(),
            "description": "Answers questions.",
            "persona": {"personaPrompt": "Be brief and concrete."},
            "tools": {"allowed": []},
        },
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


class TestConnect:
    async def test_connecting_creates_one_connection(self, api_client: AsyncClient) -> None:
        response = await api_client.post("/api/v1/channels", json={"channel": "telegram"})

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["channel"] == "telegram"
        assert body["status"] == "active"

    async def test_connecting_twice_converges_rather_than_conflicting(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        # Pressing Connect twice, or a restart re-registering, must not 409.
        await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        second = await api_client.post("/api/v1/channels", json={"channel": "telegram"})

        assert second.status_code == 201
        count = await session.scalar(select(func.count()).select_from(ChannelConnection))
        assert count == 1

    async def test_the_response_never_contains_a_credential(
        self, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient
    ) -> None:
        # Asserted against the configured values themselves rather than against
        # the word "token", which legitimately appears in "no bot token
        # configured".
        secrets = {
            "TELEGRAM_BOT_TOKEN": "111222333:AAFakeBotTokenValueForThisTest",
            "TELEGRAM_WEBHOOK_SECRET": "webhook-secret-for-this-test",
        }
        for name, value in secrets.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setenv("TELEGRAM_API_BASE_URL", "http://telegram.invalid")
        from yuno.channels.registry import reset_channel_adapters
        from yuno.core.config import reset_settings_cache

        reset_settings_cache()
        reset_channel_adapters()

        created = await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        listed = await api_client.get("/api/v1/channels")
        reset_channel_adapters()

        for value in secrets.values():
            assert value not in created.text
            assert value not in listed.text

    async def test_the_connect_request_body_has_nowhere_to_put_a_token(self) -> None:
        # A credential arriving over HTTP would end up in a request log and
        # probably a browser history, so the field simply does not exist.
        from yuno.api.schemas.channel import ChannelConnectRequest

        assert "token" not in ChannelConnectRequest.model_fields
        assert "secret" not in ChannelConnectRequest.model_fields

    async def test_health_reports_the_simulator_when_no_bot_is_configured(
        self, api_client: AsyncClient
    ) -> None:
        # Nobody should conclude from a green console that a bot is connected.
        await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        listed = await api_client.get("/api/v1/channels")

        health = listed.json()[0]["health"]
        assert health["healthy"] is True
        assert health["simulated"] is True

    async def test_assigning_an_agent_publishes_a_workflow_for_it(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        # The whole point: there is one execution path, and the generated graph
        # is visible in the editor like any other.
        agent_id = await create_agent(api_client, "telegram-answerer")

        response = await api_client.post(
            "/api/v1/channels", json={"channel": "telegram", "defaultAgentId": agent_id}
        )

        assert response.status_code == 201, response.text
        workflow = await session.scalar(
            select(Workflow).where(Workflow.slug == "channel-telegram-answerer")
        )
        assert workflow is not None
        assert workflow.published_version_id is not None
        assert str(response.json()["defaultWorkflowId"]) == str(workflow.id)

    async def test_reassigning_the_same_agent_is_idempotent(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        agent_id = await create_agent(api_client, "telegram-answerer")

        for _ in range(2):
            response = await api_client.post(
                "/api/v1/channels", json={"channel": "telegram", "defaultAgentId": agent_id}
            )
            assert response.status_code == 201

        count = await session.scalar(
            select(func.count())
            .select_from(Workflow)
            .where(Workflow.slug == "channel-telegram-answerer")
        )
        assert count == 1

    async def test_binding_an_unpublished_workflow_is_refused(
        self, api_client: AsyncClient
    ) -> None:
        # An unpublished workflow cannot run, so binding one would produce a
        # bot that silently fails on every message.
        agent_id = await create_agent(api_client)
        created = await api_client.post(
            "/api/v1/workflows",
            json={
                "slug": "draft-only",
                "name": "Draft only",
                "definition": {
                    "schemaVersion": 1,
                    "nodes": [
                        {
                            "id": "start",
                            "type": "trigger",
                            "position": {"x": 0, "y": 0},
                            "config": {},
                        },
                        {
                            "id": "a",
                            "type": "agent",
                            "position": {"x": 1, "y": 0},
                            "config": {"agentId": agent_id},
                        },
                        {"id": "e", "type": "end", "position": {"x": 2, "y": 0}, "config": {}},
                    ],
                    "edges": [
                        {"id": "e1", "source": "start", "target": "a"},
                        {"id": "e2", "source": "a", "target": "e"},
                    ],
                },
            },
        )

        response = await api_client.post(
            "/api/v1/channels",
            json={"channel": "telegram", "defaultWorkflowId": created.json()["id"]},
        )

        assert response.status_code == 422
        assert "published" in response.json()["message"]

    async def test_binding_an_unknown_workflow_is_a_404(self, api_client: AsyncClient) -> None:
        response = await api_client.post(
            "/api/v1/channels",
            json={"channel": "telegram", "defaultWorkflowId": str(uuid.uuid4())},
        )

        assert response.status_code == 404


class TestUpdate:
    async def test_disabling_a_channel(self, api_client: AsyncClient) -> None:
        connection = (
            await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        ).json()

        response = await api_client.patch(
            f"/api/v1/channels/{connection['id']}", json={"status": "disabled"}
        )

        assert response.json()["status"] == "disabled"

    async def test_setting_the_allowlist(self, api_client: AsyncClient) -> None:
        connection = (
            await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        ).json()

        response = await api_client.patch(
            f"/api/v1/channels/{connection['id']}", json={"allowedChatIds": ["123", "456"]}
        )

        assert response.json()["allowedChatIds"] == ["123", "456"]

    async def test_an_omitted_field_is_left_alone(self, api_client: AsyncClient) -> None:
        connection = (
            await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        ).json()
        await api_client.patch(
            f"/api/v1/channels/{connection['id']}", json={"allowedChatIds": ["7"]}
        )

        response = await api_client.patch(
            f"/api/v1/channels/{connection['id']}", json={"status": "disabled"}
        )

        assert response.json()["allowedChatIds"] == ["7"]


class TestWebhookRegistration:
    async def test_refuses_without_a_configured_secret(self, api_client: AsyncClient) -> None:
        connection = (
            await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        ).json()

        response = await api_client.post(f"/api/v1/channels/{connection['id']}/webhook")

        assert response.json()["registered"] is False
        assert "TELEGRAM_WEBHOOK_SECRET" in response.json()["detail"]

    async def test_refuses_a_plain_http_public_url(
        self, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient
    ) -> None:
        # Telegram refuses plain HTTP; saying so here beats a provider error.
        monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "s3cret")
        monkeypatch.setenv("API_PUBLIC_URL", "http://localhost:8000")
        from yuno.core.config import reset_settings_cache

        reset_settings_cache()
        connection = (
            await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        ).json()

        response = await api_client.post(f"/api/v1/channels/{connection['id']}/webhook")

        assert response.json()["registered"] is False
        assert "HTTPS" in response.json()["detail"]

    async def test_explains_that_the_simulator_has_no_webhook(
        self, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient
    ) -> None:
        monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "s3cret")
        monkeypatch.setenv("API_PUBLIC_URL", "https://yuno.example")
        from yuno.core.config import reset_settings_cache

        reset_settings_cache()
        connection = (
            await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        ).json()

        response = await api_client.post(f"/api/v1/channels/{connection['id']}/webhook")

        assert response.json()["registered"] is False
        assert "no bot credential" in response.json()["detail"]

    async def test_the_returned_url_masks_its_secret_segment(
        self, monkeypatch: pytest.MonkeyPatch, api_client: AsyncClient
    ) -> None:
        monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "super-secret-value")
        monkeypatch.setenv("API_PUBLIC_URL", "https://yuno.example")
        from yuno.core.config import reset_settings_cache

        reset_settings_cache()
        connection = (
            await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        ).json()

        response = await api_client.post(f"/api/v1/channels/{connection['id']}/webhook")

        assert "super-secret-value" not in response.text


class TestTestMessage:
    async def test_queues_through_the_ordinary_delivery_path(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        # A test that bypassed the worker would prove the credential works and
        # nothing else - the least interesting half of what can be broken.
        connection = (
            await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        ).json()

        response = await api_client.post(
            f"/api/v1/channels/{connection['id']}/test",
            json={"chatId": "555", "text": "ping"},
        )

        assert response.status_code == 202
        output = await session.scalar(select(ChannelOutput))
        assert output is not None
        assert output.status == ChannelOutputStatus.PENDING.value
        assert output.destination == "555"


class TestDeliveryQueueViews:
    async def test_lists_outputs_and_filters_failures(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        connection = (
            await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        ).json()
        await api_client.post(
            f"/api/v1/channels/{connection['id']}/test", json={"chatId": "1", "text": "a"}
        )
        queued = await session.scalar(select(ChannelOutput))
        assert queued is not None
        queued.status = ChannelOutputStatus.DEAD_LETTER.value
        queued.error_message = "bot was blocked"
        await session.commit()

        listed = await api_client.get("/api/v1/channel-outputs?failedOnly=true")

        assert listed.json()["total"] == 1
        assert listed.json()["items"][0]["errorMessage"] == "bot was blocked"

    async def test_replaying_a_dead_letter_returns_it_to_pending(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        connection = (
            await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        ).json()
        await api_client.post(
            f"/api/v1/channels/{connection['id']}/test", json={"chatId": "1", "text": "a"}
        )
        queued = await session.scalar(select(ChannelOutput))
        assert queued is not None
        queued.status = ChannelOutputStatus.DEAD_LETTER.value
        await session.commit()

        response = await api_client.post(f"/api/v1/channel-outputs/{queued.id}/replay")

        assert response.json()["replayed"] is True
        await session.refresh(queued)
        assert queued.status == ChannelOutputStatus.PENDING.value

    async def test_replaying_twice_does_not_send_twice(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        connection = (
            await api_client.post("/api/v1/channels", json={"channel": "telegram"})
        ).json()
        await api_client.post(
            f"/api/v1/channels/{connection['id']}/test", json={"chatId": "1", "text": "a"}
        )
        queued = await session.scalar(select(ChannelOutput))
        assert queued is not None
        queued.status = ChannelOutputStatus.DEAD_LETTER.value
        await session.commit()

        first = await api_client.post(f"/api/v1/channel-outputs/{queued.id}/replay")
        second = await api_client.post(f"/api/v1/channel-outputs/{queued.id}/replay")

        assert first.json()["replayed"] is True
        # The second finds it already pending and says so rather than queueing
        # a duplicate send.
        assert second.json()["replayed"] is False

    async def test_the_inbound_ledger_is_readable(self, api_client: AsyncClient) -> None:
        response = await api_client.get("/api/v1/channel-updates")

        assert response.status_code == 200
        assert response.json()["items"] == []


class TestTemplates:
    async def test_lists_every_shipped_template(self, api_client: AsyncClient) -> None:
        response = await api_client.get("/api/v1/workflow-templates")

        slugs = {item["slug"] for item in response.json()}
        assert {"research-pipeline", "development-pipeline"} <= slugs
        assert all(item["installed"] is False for item in response.json())

    async def test_installing_creates_agents_and_publishes_the_workflow(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        response = await api_client.post("/api/v1/workflow-templates/research-pipeline/install")

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["version"] == 1
        assert set(body["agentsCreated"]) == {
            "research-analyst",
            "technical-writer",
            "editorial-reviewer",
        }

        workflow = await session.scalar(
            select(Workflow).where(Workflow.slug == "research-pipeline")
        )
        assert workflow is not None
        assert workflow.published_version_id is not None

    async def test_the_installed_workflow_is_runnable_immediately(
        self, api_client: AsyncClient
    ) -> None:
        # No second step for an evaluator to discover.
        installed = await api_client.post("/api/v1/workflow-templates/research-pipeline/install")
        workflow_id = installed.json()["workflowId"]

        started = await api_client.post(
            f"/api/v1/workflows/{workflow_id}/runs", json={"input": "explain durable queues"}
        )

        assert started.status_code == 202, started.text

    async def test_reinstalling_reuses_agents_rather_than_overwriting_them(
        self, session: AsyncSession, api_client: AsyncClient
    ) -> None:
        # Somebody may have tuned that persona; a re-install is not a licence
        # to discard their work.
        await api_client.post("/api/v1/workflow-templates/research-pipeline/install")
        analyst = await session.scalar(select(Agent).where(Agent.slug == "research-analyst"))
        assert analyst is not None
        analyst.persona_prompt = "Hand tuned."
        await session.commit()

        second = await api_client.post("/api/v1/workflow-templates/research-pipeline/install")

        assert second.json()["agentsCreated"] == []
        assert len(second.json()["agentsReused"]) == 3
        await session.refresh(analyst)
        assert analyst.persona_prompt == "Hand tuned."

    async def test_an_unknown_template_is_a_404(self, api_client: AsyncClient) -> None:
        response = await api_client.post("/api/v1/workflow-templates/nope/install")

        assert response.status_code == 404
        assert "known" in response.json()["details"]

    async def test_listing_reflects_what_is_already_installed(
        self, api_client: AsyncClient
    ) -> None:
        await api_client.post("/api/v1/workflow-templates/customer-support/install")

        listed = await api_client.get("/api/v1/workflow-templates")
        support = next(item for item in listed.json() if item["slug"] == "customer-support")

        assert support["installed"] is True
        assert support["published"] is True
        assert support["agentsToCreate"] == []


class TestOperationsSnapshot:
    async def test_answers_on_an_empty_workspace(self, api_client: AsyncClient) -> None:
        response = await api_client.get("/api/v1/operations/snapshot")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["activeRuns"] == []
        assert body["agentsActive"] == 0

    async def test_counts_what_actually_exists(self, api_client: AsyncClient) -> None:
        await create_agent(api_client, "counted")
        await api_client.post("/api/v1/workflow-templates/customer-support/install")

        body = (await api_client.get("/api/v1/operations/snapshot")).json()

        # One created here plus the two the template installs.
        assert body["agentsActive"] == 3

    async def test_reports_queue_availability_rather_than_a_misleading_zero(
        self, api_client: AsyncClient
    ) -> None:
        # Zero and "I could not read Redis" look identical as a number and mean
        # opposite things.
        body = (await api_client.get("/api/v1/operations/snapshot")).json()

        assert {queue["name"] for queue in body["queues"]} == {"yuno:jobs", "yuno:cron"}
        assert all("available" in queue for queue in body["queues"])

    async def test_reports_worker_liveness(self, api_client: AsyncClient) -> None:
        body = (await api_client.get("/api/v1/operations/snapshot")).json()

        assert {worker["name"] for worker in body["workers"]} == {"worker", "scheduler"}

    async def test_shows_a_run_in_flight_with_the_node_it_is_on(
        self, api_client: AsyncClient
    ) -> None:
        installed = await api_client.post("/api/v1/workflow-templates/research-pipeline/install")
        await api_client.post(
            f"/api/v1/workflows/{installed.json()['workflowId']}/runs",
            json={"input": "explain queues"},
        )

        body = (await api_client.get("/api/v1/operations/snapshot")).json()

        assert len(body["activeRuns"]) == 1
        # Nothing has executed it yet - no worker is running in this test - so
        # the run is sitting on its queued trigger.
        assert body["activeRuns"][0]["currentNode"] == "start"
        assert body["nodesQueued"] == 1


class TestReadiness:
    async def test_reports_channel_and_workers_without_blocking(
        self, api_client: AsyncClient
    ) -> None:
        # A dead bot or a stopped worker must not take configuration and
        # history down with it.
        response = await api_client.get("/health/ready")

        names = {component["name"] for component in response.json()["components"]}
        assert {
            "database",
            "redis",
            "migrations",
            "runtime",
            "channel",
            "worker",
            "scheduler",
        } <= names
        assert response.json()["status"] == "ready"

    async def test_the_channel_component_names_the_simulator(self, api_client: AsyncClient) -> None:
        response = await api_client.get("/health/ready")
        channel = next(
            component
            for component in response.json()["components"]
            if component["name"] == "channel"
        )

        assert channel["data"]["kind"] == "telegram"
        assert channel["data"]["simulated"] is True


async def test_workspace_scoping_is_not_lost(
    session: AsyncSession, api_client: AsyncClient
) -> None:
    """Every new row belongs to the caller's workspace."""
    await api_client.post("/api/v1/channels", json={"channel": "telegram"})

    connection = await session.scalar(select(ChannelConnection))
    assert connection is not None
    assert connection.workspace_id == WORKSPACE_ID
