"""Turning an inbound channel message into platform work.

The order of operations is the whole design, and it is not negotiable:

    record the update  ->  screen it  ->  start a run  ->  reply later

Recording comes first because the deduplication key is the provider's own update
id, and a key that is only written *after* the run exists cannot stop a retried
webhook from starting a second one. The insert is `ON CONFLICT DO NOTHING`, so
the second arrival loses the race, learns it lost, and does nothing.

Everything after that is ordinary platform machinery. Telegram gets no shortcut:
it starts a published workflow exactly the way the console does, through
`WorkflowService.start_run`, and its reply leaves through the same
`channel_outputs` delivery worker every other outbound message uses. There is no
Telegram-shaped hole in the middle of the platform.

Refusals are recorded, not silently dropped. An operator looking at the ledger
can tell a bot nobody messaged from a bot whose messages were all rejected, and
that is nearly always the question being asked.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from yuno.channels.base import InboundMessage
from yuno.core.ids import new_correlation_id, new_id
from yuno.core.logging import get_logger
from yuno.db.models.channel import ChannelConnection, ChannelUpdate
from yuno.db.models.workflow import ChannelOutput
from yuno.db.repositories.channel import ChannelRepository
from yuno.db.repositories.workflow import WorkflowRepository
from yuno.domain import event_types
from yuno.domain.enums import (
    ChannelOutputStatus,
    ChannelStatus,
    ChannelUpdateStatus,
    TriggerType,
)
from yuno.domain.guardrails import check_ingress
from yuno.domain.policies import GuardrailPolicy
from yuno.services.dispatch import SideEffects
from yuno.services.events import EventService
from yuno.services.workflows import WorkflowService

logger = get_logger("yuno.channel.ingress")

MAX_INBOUND_CHARS = 8_000
"""Ceiling on an inbound message before it is stored or turned into a prompt.

Well under Telegram's own 4096-character limit per message multiplied by the
handful of segments a client will send, and far below the agent input budget, so
a long paste is refused clearly rather than silently truncated downstream."""

HELP_TEXT = (
    "<b>Yuno</b> - durable agent orchestration.\n\n"
    "Send a message and the connected workflow answers it.\n\n"
    "<b>Commands</b>\n"
    "/help - this message\n"
    "/status - what this chat has running\n"
    "/run &lt;workflow&gt; &lt;request&gt; - run a specific workflow\n"
    "/workflows - list the workflows you can run"
)


@dataclass(frozen=True, slots=True)
class IngressOutcome:
    """What the platform did with one inbound message."""

    status: str
    """`accepted`, `duplicate`, `ignored`, or `rejected`."""
    reason: str = ""
    run_id: uuid.UUID | None = None
    update_record_id: uuid.UUID | None = None
    reply: str = ""
    """A reply owed immediately, already persisted as a channel output."""
    output_id: uuid.UUID | None = None
    chat_id: str = ""

    @property
    def accepted(self) -> bool:
        return self.status == "accepted"


@dataclass
class IngressResult:
    """The outcome plus the side effects the caller must flush after commit."""

    outcome: IngressOutcome
    effects: SideEffects = field(default_factory=SideEffects)


class ChannelIngressService:
    """Ingests one inbound message inside the caller's transaction."""

    def __init__(self, session: AsyncSession, *, workspace_id: uuid.UUID) -> None:
        self._session = session
        self._workspace_id = workspace_id
        self._channels = ChannelRepository(session)
        self._workflows = WorkflowRepository(session)
        self._events = EventService(session)

    async def ingest(
        self,
        message: InboundMessage,
        *,
        allowed_chat_ids: list[str] | None = None,
        now: datetime | None = None,
    ) -> IngressResult:
        moment = now or datetime.now(UTC)
        correlation = new_correlation_id()
        connection = await self._channels.get_connection(self._workspace_id, message.channel)

        record = ChannelUpdate(
            id=new_id(),
            workspace_id=self._workspace_id,
            connection_id=connection.id if connection else None,
            channel=message.channel,
            external_update_id=message.update_id,
            chat_id=message.chat_id,
            external_message_id=message.external_message_id,
            sender=message.sender[:120],
            kind=message.kind,
            command=message.command[:32],
            status=ChannelUpdateStatus.ACCEPTED.value,
            reason="",
            attachments=[item.as_payload() for item in message.attachments],
            text_chars=len(message.text),
            correlation_id=correlation,
            received_at=moment,
        )

        stored = await self._channels.record_update(record)
        if stored is None:
            # Someone already recorded this update id. The first arrival owns
            # the effect; this one must produce nothing at all.
            logger.info(
                "channel.duplicate_update",
                channel=message.channel,
                update_id=message.update_id,
            )
            self._events.append(
                workspace_id=self._workspace_id,
                type=event_types.CHANNEL_MESSAGE_DUPLICATE,
                payload={"channel": message.channel, "updateId": message.update_id},
                correlation_id=correlation,
            )
            result = IngressResult(
                IngressOutcome(
                    status="duplicate", reason="already_processed", chat_id=message.chat_id
                )
            )
            result.effects.notifications.merge(self._events.pending)
            return result

        refusal = self._screen(message, connection, allowed_chat_ids)
        if refusal is not None:
            return await self._refuse(stored, message, refusal, correlation=correlation, now=moment)

        # `_screen` refuses a missing connection, so reaching here means there is
        # one. Re-checking keeps that fact visible to the type checker instead of
        # relying on a reader tracing the screening rules.
        assert connection is not None
        await self._channels.touch_inbound(connection.id, now=moment)

        self._events.append(
            workspace_id=self._workspace_id,
            type=event_types.CHANNEL_MESSAGE_RECEIVED,
            payload={
                "channel": message.channel,
                "updateId": message.update_id,
                "chatId": message.chat_id,
                "sender": message.sender,
                "command": message.command,
                "edited": message.edited,
                "attachments": len(message.attachments),
                "inputChars": len(message.text),
            },
            correlation_id=correlation,
        )

        return await self._route(stored, message, connection, correlation=correlation, now=moment)

    # --- screening --------------------------------------------------------

    def _screen(
        self,
        message: InboundMessage,
        connection: ChannelConnection | None,
        allowed_chat_ids: list[str] | None,
    ) -> tuple[str, str] | None:
        """The ingress guardrail. Returns `(reason, operator message)` or None."""
        if connection is None:
            return ("not_connected", "This channel is not connected to a workspace.")
        if connection.status != ChannelStatus.ACTIVE.value:
            return ("channel_disabled", "This channel is currently disabled.")

        allowed = (
            allowed_chat_ids if allowed_chat_ids is not None else list(connection.allowed_chat_ids)
        )
        # An empty allowlist means every chat, which is the local default. It is
        # a real decision, so the refusal path is exercised only when someone
        # has actually narrowed it.
        if allowed and message.chat_id not in {str(item) for item in allowed}:
            return ("chat_not_allowed", "This chat is not on the allowlist for this bot.")

        if message.edited:
            # Bot API 10.2 delivers an edit as a separate update with its own
            # id. Re-running the workflow would produce a second answer to a
            # question that was only asked once, so the edit is recorded and
            # dropped rather than treated as a new request.
            return ("edit_ignored", "Edited messages are recorded but not re-run.")

        if not message.text.strip():
            # A sticker, a photo with no caption, a location. The attachment
            # metadata is already on the record; there is simply no prompt.
            return ("no_text", "There was no text to act on.")

        verdict = check_ingress(message.text, GuardrailPolicy(max_input_chars=MAX_INBOUND_CHARS))
        if not verdict.allowed:
            return ("input_too_large", verdict.reason)
        return None

    async def _refuse(
        self,
        record: ChannelUpdate,
        message: InboundMessage,
        refusal: tuple[str, str],
        *,
        correlation: str,
        now: datetime,
    ) -> IngressResult:
        reason, detail = refusal
        # `ignored` is "nothing to do here"; `rejected` is "you were not allowed
        # to do that". Only the second is worth an operator's attention.
        ignored = reason in {"edit_ignored", "no_text"}
        record.status = (
            ChannelUpdateStatus.IGNORED.value if ignored else ChannelUpdateStatus.REJECTED.value
        )
        record.reason = reason[:64]

        self._events.append(
            workspace_id=self._workspace_id,
            type=event_types.CHANNEL_MESSAGE_REJECTED,
            payload={
                "channel": message.channel,
                "updateId": message.update_id,
                "chatId": message.chat_id,
                "reason": reason,
                "ignored": ignored,
            },
            correlation_id=correlation,
        )
        logger.info(
            "channel.update_refused",
            channel=message.channel,
            update_id=message.update_id,
            reason=reason,
        )

        result = IngressResult(
            IngressOutcome(
                status="ignored" if ignored else "rejected",
                reason=reason,
                update_record_id=record.id,
                chat_id=message.chat_id,
            )
        )
        # A chat that is not on the allowlist is told nothing at all: replying
        # would confirm the bot exists and turn the allowlist into an oracle.
        # Every other refusal gets an explanation, because silence there just
        # looks broken.
        if not ignored and reason != "chat_not_allowed":
            output = await self._queue_reply(
                message, f"Sorry - {detail}", correlation=correlation, now=now
            )
            if output is not None:
                result.effects.enqueue_channel_output(output.id)
                result = IngressResult(
                    IngressOutcome(
                        status="rejected",
                        reason=reason,
                        update_record_id=record.id,
                        reply=detail,
                        output_id=output.id,
                        chat_id=message.chat_id,
                    ),
                    effects=result.effects,
                )

        result.effects.notifications.merge(self._events.pending)
        return result

    # --- routing ----------------------------------------------------------

    async def _route(
        self,
        record: ChannelUpdate,
        message: InboundMessage,
        connection: ChannelConnection,
        *,
        correlation: str,
        now: datetime,
    ) -> IngressResult:
        if message.command in {"start", "help"}:
            return await self._answer_directly(
                record, message, HELP_TEXT, correlation=correlation, now=now
            )
        if message.command == "workflows":
            return await self._answer_directly(
                record, message, await self._workflow_list_text(), correlation=correlation, now=now
            )
        if message.command == "status":
            return await self._answer_directly(
                record,
                message,
                await self._status_text(message.chat_id),
                correlation=correlation,
                now=now,
            )

        if message.command == "run":
            slug, _, request = message.arguments.partition(" ")
            if not slug or not request.strip():
                return await self._answer_directly(
                    record,
                    message,
                    "Usage: <code>/run &lt;workflow&gt; &lt;request&gt;</code>",
                    correlation=correlation,
                    now=now,
                )
            return await self._start_workflow(
                record,
                message,
                slug=slug,
                request=request.strip(),
                correlation=correlation,
                now=now,
            )

        if message.command:
            return await self._answer_directly(
                record,
                message,
                f"Unknown command <code>/{message.command}</code>. Try /help.",
                correlation=correlation,
                now=now,
            )

        if connection.default_workflow_id is None:
            return await self._answer_directly(
                record,
                message,
                "No workflow is connected to this chat yet. "
                "Assign one in the Yuno console under Channels, or use /run.",
                correlation=correlation,
                now=now,
            )

        workflow = await self._workflows.get(self._workspace_id, connection.default_workflow_id)
        if workflow is None:  # pragma: no cover - the FK is ON DELETE SET NULL
            return await self._answer_directly(
                record,
                message,
                "The connected workflow no longer exists.",
                correlation=correlation,
                now=now,
            )
        return await self._start_workflow(
            record,
            message,
            slug=workflow.slug,
            request=message.text,
            correlation=correlation,
            now=now,
        )

    async def _start_workflow(
        self,
        record: ChannelUpdate,
        message: InboundMessage,
        *,
        slug: str,
        request: str,
        correlation: str,
        now: datetime,
    ) -> IngressResult:
        workflow = await self._workflows.get_by_slug(self._workspace_id, slug)
        if workflow is None:
            return await self._answer_directly(
                record,
                message,
                f"No workflow called <code>{slug}</code>. Try /workflows.",
                correlation=correlation,
                now=now,
            )

        effects = SideEffects()
        service = WorkflowService(self._session, workspace_id=self._workspace_id)
        try:
            started = await service.start_run(
                workflow.id,
                input_text=request,
                # `chatId` is what a `telegram_output` node with
                # `chatSource: trigger` resolves its destination from, which is
                # how the answer finds its way back to this conversation
                # without any node needing to know about Telegram.
                context={
                    "chatId": message.chat_id,
                    "channel": message.channel,
                    "sender": message.sender,
                    "replyToMessageId": message.external_message_id,
                },
                trigger_type=TriggerType.TELEGRAM,
                # Derived from the update id, so a replay that somehow got past
                # the ledger still cannot produce a second run reference.
                trigger_ref=f"{message.channel}:{message.update_id}",
                correlation_id=correlation,
                effects=effects,
            )
        except Exception as failure:  # noqa: BLE001 - a bad workflow answers the chat
            logger.warning(
                "channel.run_start_failed",
                slug=slug,
                error=type(failure).__name__,
            )
            detail = getattr(failure, "message", None) or "that workflow could not be started"
            return await self._answer_directly(
                record, message, f"Sorry - {detail}", correlation=correlation, now=now
            )

        await self._channels.attach_run(record.id, run_id=started.run_id)
        effects.notifications.merge(self._events.pending)
        logger.info(
            "channel.run_started",
            channel=message.channel,
            update_id=message.update_id,
            run_id=str(started.run_id),
            workflow=slug,
        )
        return IngressResult(
            IngressOutcome(
                status="accepted",
                reason="workflow_started",
                run_id=started.run_id,
                update_record_id=record.id,
                chat_id=message.chat_id,
            ),
            effects=effects,
        )

    # --- direct replies ---------------------------------------------------

    async def _answer_directly(
        self,
        record: ChannelUpdate,
        message: InboundMessage,
        text: str,
        *,
        correlation: str,
        now: datetime,
    ) -> IngressResult:
        """Answer without starting a run.

        Still a durable `channel_outputs` row delivered by the same worker, so a
        `/help` reply survives a crash between the request and the send exactly
        as an agent answer does.
        """
        output = await self._queue_reply(message, text, correlation=correlation, now=now)
        result = IngressResult(
            IngressOutcome(
                status="accepted",
                reason="direct_reply",
                update_record_id=record.id,
                reply=text,
                output_id=output.id if output else None,
                chat_id=message.chat_id,
            )
        )
        if output is not None:
            result.effects.enqueue_channel_output(output.id)
        result.effects.notifications.merge(self._events.pending)
        return result

    async def _queue_reply(
        self, message: InboundMessage, text: str, *, correlation: str, now: datetime
    ) -> ChannelOutput | None:
        output = ChannelOutput(
            id=new_id(),
            workspace_id=self._workspace_id,
            run_id=None,
            run_node_id=None,
            channel=message.channel,
            destination=message.chat_id,
            body=text,
            status=ChannelOutputStatus.PENDING.value,
            # One reply per inbound update: a redelivered webhook that somehow
            # reached this far still cannot produce a second answer.
            dedupe_key=f"{message.channel}:update:{message.update_id}",
            available_at=now,
            reply_to_external_id=message.external_message_id,
        )
        stored = await self._channels.insert_output(output)
        if stored is None:
            return None

        self._events.append(
            workspace_id=self._workspace_id,
            type=event_types.CHANNEL_OUTPUT_RECORDED,
            payload={
                "channel": message.channel,
                "destination": message.chat_id,
                "outputId": str(stored.id),
                "bodyChars": len(text),
                "source": "command",
            },
            correlation_id=correlation,
        )
        return stored

    # --- command answers --------------------------------------------------

    async def _workflow_list_text(self) -> str:
        workflows, _ = await self._workflows.list(self._workspace_id, limit=20, offset=0)
        runnable = [item for item in workflows if item.published_version_id is not None]
        if not runnable:
            return "No workflow has been published yet."
        lines = [f"<code>{item.slug}</code> - {item.name}" for item in runnable]
        return (
            "<b>Published workflows</b>\n" + "\n".join(lines) + "\n\nRun one with /run &lt;slug&gt;"
        )

    async def _status_text(self, chat_id: str) -> str:
        from sqlalchemy import select

        from yuno.db.models.run import WorkflowRun

        rows = await self._session.scalars(
            select(WorkflowRun)
            .join(ChannelUpdate, ChannelUpdate.run_id == WorkflowRun.id)
            .where(
                ChannelUpdate.workspace_id == self._workspace_id,
                ChannelUpdate.chat_id == chat_id,
            )
            .order_by(WorkflowRun.created_at.desc())
            .limit(5)
        )
        recent = list(rows)
        if not recent:
            return "Nothing has run from this chat yet."
        lines = [
            f"{run.created_at:%H:%M:%S} - <b>{run.status}</b> ({str(run.id)[:8]})" for run in recent
        ]
        return "<b>Recent runs from this chat</b>\n" + "\n".join(lines)


def resolve_allowed_chats(connection: ChannelConnection | None, configured: list[int]) -> list[str]:
    """Merge the stored allowlist with the configured one.

    Configuration wins when it is set. An operator who pins
    `TELEGRAM_ALLOWED_CHAT_IDS` in the environment expects it to hold regardless
    of what the console was used to change.
    """
    if configured:
        return [str(chat_id) for chat_id in configured]
    if connection is None:
        return []
    return [str(item) for item in connection.allowed_chat_ids]


__all__ = [
    "HELP_TEXT",
    "MAX_INBOUND_CHARS",
    "ChannelIngressService",
    "IngressOutcome",
    "IngressResult",
    "resolve_allowed_chats",
]
