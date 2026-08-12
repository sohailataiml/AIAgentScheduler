"""Channel administration: connecting, binding, webhooks, and health.

The interesting decision here is what "assign an agent to a channel" means.

The obvious implementation is a second execution path: if a workflow is bound
run the engine, otherwise run one agent turn directly and post its answer. That
would mean two ways to answer a message, two places for guardrails and memory to
be applied, and a demo where half the product is invisible because the run has
no graph.

So assigning an agent instead *creates and publishes a one-agent workflow* -
trigger, agent, channel reply, end - and binds that. There is exactly one
execution path, the graph is visible in the editor, and the run detail shows the
same timeline it shows for anything else. Composition rather than a special case.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from yuno.api.schemas.workflow import WorkflowCreate, WorkflowUpdate
from yuno.channels.base import ChannelAdapter, ChannelError, WebhookCapable
from yuno.channels.telegram.adapter import ALLOWED_UPDATE_TYPES
from yuno.channels.telegram.protocol import CHANNEL, mask_webhook_url
from yuno.core.config import Settings
from yuno.core.errors import NotFoundError, ValidationFailedError
from yuno.core.ids import new_id
from yuno.core.logging import get_logger
from yuno.db.models.channel import ChannelConnection
from yuno.db.models.workflow import ChannelOutput
from yuno.db.repositories.agent import AgentRepository
from yuno.db.repositories.channel import ChannelRepository
from yuno.db.repositories.workflow import WorkflowRepository
from yuno.domain import event_types
from yuno.domain.enums import ChannelKind, ChannelMode, ChannelOutputStatus, ChannelStatus
from yuno.services.dispatch import SideEffects
from yuno.services.events import EventService
from yuno.services.workflows import WorkflowService

logger = get_logger("yuno.channels.admin")

WEBHOOK_PATH_PREFIX = "/integrations/telegram/webhook"


@dataclass(frozen=True, slots=True)
class ConnectionSummary:
    """A connection plus the counts the console renders next to it."""

    connection: ChannelConnection
    workflow_slug: str = ""
    pending_deliveries: int = 0
    failed_deliveries: int = 0


class ChannelAdminService:
    """Everything the console does to a channel, inside one transaction."""

    def __init__(
        self, session: AsyncSession, *, workspace_id: uuid.UUID, settings: Settings
    ) -> None:
        self._session = session
        self._workspace_id = workspace_id
        self._settings = settings
        self._channels = ChannelRepository(session)
        self._workflows = WorkflowRepository(session)
        self._agents = AgentRepository(session)
        self._events = EventService(session)

    @property
    def events(self) -> EventService:
        return self._events

    # --- reads ------------------------------------------------------------

    async def summaries(self) -> list[ConnectionSummary]:
        connections = await self._channels.list_connections(self._workspace_id)
        counts = await self._channels.count_outputs_by_status(self._workspace_id)
        pending = counts.get(ChannelOutputStatus.PENDING.value, 0) + counts.get(
            ChannelOutputStatus.RETRY_WAIT.value, 0
        )
        failed = counts.get(ChannelOutputStatus.DEAD_LETTER.value, 0) + counts.get(
            ChannelOutputStatus.FAILED.value, 0
        )

        summaries: list[ConnectionSummary] = []
        for connection in connections:
            slug = ""
            if connection.default_workflow_id is not None:
                workflow = await self._workflows.get(
                    self._workspace_id, connection.default_workflow_id
                )
                slug = workflow.slug if workflow else ""
            summaries.append(
                ConnectionSummary(
                    connection=connection,
                    workflow_slug=slug,
                    pending_deliveries=pending,
                    failed_deliveries=failed,
                )
            )
        return summaries

    async def get(self, connection_id: uuid.UUID) -> ChannelConnection:
        connection = await self._channels.get_connection_by_id(self._workspace_id, connection_id)
        if connection is None:
            raise NotFoundError(
                "Channel connection not found.", details={"connectionId": str(connection_id)}
            )
        return connection

    # --- connect / bind ---------------------------------------------------

    async def connect(
        self,
        *,
        channel: ChannelKind = ChannelKind.TELEGRAM,
        default_workflow_id: uuid.UUID | None = None,
        default_agent_id: uuid.UUID | None = None,
        allowed_chat_ids: list[str] | None = None,
        mode: ChannelMode = ChannelMode.WEBHOOK,
        adapter: ChannelAdapter | None = None,
        correlation_id: str = "",
    ) -> ChannelConnection:
        """Create or reconfigure the workspace's connection to one channel."""
        workflow_id = await self._resolve_binding(default_workflow_id, default_agent_id)

        identity: dict[str, Any] = {}
        if adapter is not None:
            health = await adapter.health()
            identity = {
                "external_id": str(health.data.get("botId", ""))[:64],
                "display_name": str(health.data.get("username", "") or health.detail)[:120],
            }
            if not health.healthy:
                # Recorded rather than raised: an operator who has not started
                # the bot yet should still be able to bind a workflow and see
                # why the console is showing the channel as unhealthy.
                identity["last_error"] = health.detail[:500]

        values: dict[str, Any] = {
            "status": ChannelStatus.ACTIVE.value,
            "mode": mode.value,
            "default_workflow_id": workflow_id,
            "default_agent_id": default_agent_id,
            "allowed_chat_ids": [str(item) for item in (allowed_chat_ids or [])],
            **identity,
        }
        connection = await self._channels.upsert_connection(
            self._workspace_id, channel.value, **values
        )

        self._events.append(
            workspace_id=self._workspace_id,
            type=event_types.CHANNEL_CONNECTED,
            payload={
                "channel": channel.value,
                "mode": mode.value,
                "workflowId": str(workflow_id) if workflow_id else "",
                "allowedChats": len(values["allowed_chat_ids"]),
            },
            correlation_id=correlation_id,
        )
        return connection

    async def update(
        self, connection_id: uuid.UUID, changes: dict[str, Any], *, correlation_id: str = ""
    ) -> ChannelConnection:
        await self.get(connection_id)

        values: dict[str, Any] = {}
        if "status" in changes and changes["status"] is not None:
            values["status"] = ChannelStatus(changes["status"]).value
        if "mode" in changes and changes["mode"] is not None:
            values["mode"] = ChannelMode(changes["mode"]).value
        if "allowed_chat_ids" in changes and changes["allowed_chat_ids"] is not None:
            values["allowed_chat_ids"] = [str(item) for item in changes["allowed_chat_ids"]]

        agent_id = changes.get("default_agent_id")
        workflow_id = changes.get("default_workflow_id")
        if agent_id is not None or workflow_id is not None:
            values["default_workflow_id"] = await self._resolve_binding(workflow_id, agent_id)
            values["default_agent_id"] = agent_id

        updated = await self._channels.update_connection(connection_id, **values)
        if updated is None:  # pragma: no cover - existence checked above
            raise NotFoundError("Channel connection not found.")

        self._events.append(
            workspace_id=self._workspace_id,
            type=event_types.CHANNEL_UPDATED,
            payload={"channel": updated.channel, "changed": sorted(values)},
            correlation_id=correlation_id,
        )
        return updated

    async def _resolve_binding(
        self, workflow_id: uuid.UUID | None, agent_id: uuid.UUID | None
    ) -> uuid.UUID | None:
        """Decide which workflow answers this channel.

        An explicit workflow always wins. An agent is turned into a workflow
        rather than becoming a second execution path - see the module docstring.
        """
        if workflow_id is not None:
            workflow = await self._workflows.get(self._workspace_id, workflow_id)
            if workflow is None:
                raise NotFoundError("Workflow not found.", details={"workflowId": str(workflow_id)})
            if workflow.published_version_id is None:
                raise ValidationFailedError(
                    "That workflow has no published version, so it cannot answer a chat.",
                    details={"workflowId": str(workflow_id), "slug": workflow.slug},
                )
            return workflow.id

        if agent_id is None:
            return None

        agent = await self._agents.get(self._workspace_id, agent_id)
        if agent is None:
            raise NotFoundError("Agent not found.", details={"agentId": str(agent_id)})
        return await self._ensure_agent_workflow(agent.id, agent.slug, agent.name)

    async def _ensure_agent_workflow(self, agent_id: uuid.UUID, slug: str, name: str) -> uuid.UUID:
        """Create and publish a one-agent workflow for a channel binding.

        Idempotent by slug: re-assigning the same agent republishes rather than
        colliding, and an operator who edits the generated graph afterwards
        keeps their edits until they reassign.
        """
        workflow_slug = f"channel-{slug}"[:80]
        definition = single_agent_workflow(str(agent_id), name)

        existing = await self._workflows.get_by_slug(self._workspace_id, workflow_slug)
        service = WorkflowService(self._session, workspace_id=self._workspace_id)

        if existing is None:
            workflow = await service.create(
                WorkflowCreate.model_validate(
                    {
                        "slug": workflow_slug,
                        "name": f"{name} on Telegram",
                        "description": (
                            f"Answers Telegram messages with the {name} agent. "
                            "Generated when the agent was assigned to the channel; "
                            "edit it like any other workflow."
                        ),
                        "definition": definition,
                    }
                )
            )
        else:
            workflow = existing
            if workflow.published_version_id is None:
                await service.update(
                    workflow.id, WorkflowUpdate.model_validate({"definition": definition})
                )

        if workflow.published_version_id is None:
            await service.publish(workflow.id, created_by="channel-binding")
        return workflow.id

    # --- webhook ----------------------------------------------------------

    def webhook_url(self) -> str:
        """The public URL Telegram should post to.

        Empty when no secret segment is configured. An ingress endpoint that
        anyone can find by guessing is not something to default into.
        """
        segment = self._settings.telegram_webhook_segment
        if not segment:
            return ""
        base = self._settings.api_public_url.rstrip("/")
        return f"{base}{WEBHOOK_PATH_PREFIX}/{segment}"

    async def register_webhook(
        self, connection_id: uuid.UUID, adapter: ChannelAdapter, *, drop_pending: bool = False
    ) -> tuple[bool, str]:
        """Point the provider at this deployment. Returns `(registered, detail)`."""
        connection = await self.get(connection_id)
        url = self.webhook_url()
        if not url:
            return (
                False,
                "Set TELEGRAM_WEBHOOK_SECRET before registering a webhook: without it "
                "the endpoint cannot tell a real delivery from anyone who found the URL.",
            )
        if not url.startswith("https://"):
            # Telegram refuses plain HTTP outright, and finding that out from a
            # provider error is a worse experience than being told here.
            return (
                False,
                f"Telegram only accepts an HTTPS webhook. API_PUBLIC_URL is {url}. "
                "Use a tunnel (see docs/DEMO.md) or run the poller instead.",
            )

        if not isinstance(adapter, WebhookCapable):
            return (
                False,
                "This channel has no bot credential configured, so there is no "
                "provider webhook to register. Messages posted to the webhook "
                "endpoint are still ingested.",
            )

        try:
            await adapter.register_webhook(
                url=url,
                secret_token=self._settings.telegram_webhook_secret,
                drop_pending_updates=drop_pending,
            )
        except ChannelError as failure:
            await self._channels.update_connection(
                connection.id, webhook_registered=False, last_error=failure.message[:500]
            )
            return (False, failure.message)

        await self._channels.update_connection(
            connection.id,
            webhook_registered=True,
            webhook_url=mask_webhook_url(url),
            mode=ChannelMode.WEBHOOK.value,
            last_error=None,
        )
        logger.info("channel.webhook_registered", channel=connection.channel)
        return (True, "Webhook registered.")

    async def unregister_webhook(
        self, connection_id: uuid.UUID, adapter: ChannelAdapter
    ) -> tuple[bool, str]:
        connection = await self.get(connection_id)
        if not isinstance(adapter, WebhookCapable):
            await self._channels.update_connection(connection.id, webhook_registered=False)
            return (True, "No provider webhook to remove.")

        try:
            await adapter.unregister_webhook()
        except ChannelError as failure:
            return (False, failure.message)

        await self._channels.update_connection(
            connection.id, webhook_registered=False, webhook_url=""
        )
        return (True, "Webhook removed.")

    # --- test message -----------------------------------------------------

    async def queue_test_message(
        self, connection: ChannelConnection, *, chat_id: str, text: str, correlation_id: str = ""
    ) -> ChannelOutput:
        """Queue a test send through the ordinary delivery path.

        Not a direct provider call: a test that bypasses the delivery worker
        proves the credential works and nothing else, which is the least
        interesting half of what can be broken.
        """
        now = datetime.now(UTC)
        output = ChannelOutput(
            id=new_id(),
            workspace_id=self._workspace_id,
            run_id=None,
            run_node_id=None,
            channel=connection.channel,
            destination=chat_id,
            body=text,
            status=ChannelOutputStatus.PENDING.value,
            dedupe_key=f"{connection.channel}:test:{new_id()}",
            available_at=now,
            max_attempts=self._settings.channel_delivery_max_attempts,
        )
        stored = await self._channels.insert_output(output)
        if stored is None:  # pragma: no cover - the key is freshly generated
            raise ValidationFailedError("Could not queue the test message.")

        self._events.append(
            workspace_id=self._workspace_id,
            type=event_types.CHANNEL_OUTPUT_RECORDED,
            payload={
                "channel": connection.channel,
                "destination": chat_id,
                "outputId": str(stored.id),
                "bodyChars": len(text),
                "source": "test",
            },
            correlation_id=correlation_id,
        )
        return stored

    async def replay_output(
        self, output_id: uuid.UUID, *, correlation_id: str = ""
    ) -> tuple[bool, SideEffects]:
        """Return a failed or dead-lettered send to the queue."""
        effects = SideEffects()
        output = await self._channels.get_output(self._workspace_id, output_id)
        if output is None:
            raise NotFoundError("Channel output not found.", details={"outputId": str(output_id)})

        reopened = await self._channels.reopen_output(
            output_id, max_attempts=self._settings.channel_delivery_max_attempts
        )
        if not reopened:
            return (False, effects)

        self._events.append(
            workspace_id=self._workspace_id,
            type=event_types.CHANNEL_OUTPUT_REPLAYED,
            payload={"channel": output.channel, "outputId": str(output_id)},
            correlation_id=correlation_id,
            run_id=output.run_id,
        )
        effects.enqueue_channel_output(output_id)
        effects.notifications.merge(self._events.pending)
        return (True, effects)


def single_agent_workflow(agent_id: str, agent_name: str) -> dict[str, Any]:
    """The graph generated when an agent is assigned to a channel.

    Four nodes and no cleverness. It exists so that "an agent answers Telegram"
    and "a workflow answers Telegram" are the same sentence to the executor.
    """
    return {
        "schemaVersion": 1,
        "nodes": [
            {
                "id": "start",
                "type": "trigger",
                "label": "Message",
                "position": {"x": 40, "y": 160},
                "config": {},
            },
            {
                "id": "agent",
                "type": "agent",
                "label": agent_name[:60] or "Agent",
                "position": {"x": 300, "y": 160},
                "config": {"agentId": agent_id, "inputTemplate": "{input}"},
            },
            {
                "id": "reply",
                "type": "telegram_output",
                "label": "Reply",
                "position": {"x": 560, "y": 160},
                "config": {"chatSource": "trigger"},
            },
            {
                "id": "done",
                "type": "end",
                "label": "Done",
                "position": {"x": 820, "y": 160},
                "config": {},
            },
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "agent"},
            {"id": "e2", "source": "agent", "target": "reply"},
            {"id": "e3", "source": "reply", "target": "done"},
        ],
        "limits": {"maxNodeExecutions": 12, "maxRunSeconds": 300},
    }


__all__ = [
    "ALLOWED_UPDATE_TYPES",
    "CHANNEL",
    "WEBHOOK_PATH_PREFIX",
    "ChannelAdminService",
    "ConnectionSummary",
    "single_agent_workflow",
]
