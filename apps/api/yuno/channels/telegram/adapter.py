"""The Telegram implementation of `ChannelAdapter`."""

from __future__ import annotations

from typing import Any

from yuno.channels.base import (
    ChannelAdapter,
    ChannelError,
    ChannelHealth,
    OutboundMessage,
    SendResult,
    WebhookStatus,
)
from yuno.channels.telegram.client import TelegramClient
from yuno.channels.telegram.protocol import (
    BOT_API_VERSION,
    CHANNEL,
    build_send_message,
    escape_html,
    mask_webhook_url,
    split_message,
)
from yuno.core.logging import get_logger

logger = get_logger("yuno.channel.telegram")

ALLOWED_UPDATE_TYPES: tuple[str, ...] = ("message", "edited_message")
"""The update kinds this platform subscribes to."""


class TelegramAdapter(ChannelAdapter):
    """Sends and health-checks over the Bot API.

    Inbound normalisation lives in `protocol.parse_update` rather than here,
    because updates arrive at an HTTP endpoint and through a poller, and neither
    of those should have to construct an adapter to understand a payload.
    """

    def __init__(self, client: TelegramClient) -> None:
        self._client = client

    @property
    def channel(self) -> str:
        return CHANNEL

    async def health(self) -> ChannelHealth:
        """Ask the provider who this bot is. Never raises."""
        try:
            me = await self._client.get_me()
        except ChannelError as failure:
            return ChannelHealth(CHANNEL, False, detail=failure.message)
        except Exception as failure:  # noqa: BLE001 - health must not raise
            return ChannelHealth(CHANNEL, False, detail=type(failure).__name__)

        username = str(me.get("username", ""))
        return ChannelHealth(
            CHANNEL,
            True,
            detail=f"@{username}" if username else "connected",
            data={
                "botId": str(me.get("id", "")),
                "username": username,
                "apiVersion": BOT_API_VERSION,
            },
        )

    async def send(self, message: OutboundMessage) -> SendResult:
        """Deliver one message, splitting it if Telegram would refuse the length.

        The text is escaped *before* splitting, because the documented 4096
        ceiling is "after entities parsing" - splitting first can produce a
        segment that fits as source and overflows once `&` becomes `&amp;`.

        A split body is several `sendMessage` calls and therefore not atomic. If
        the third of four fails the whole output is retried, and the chat sees
        the first two twice. That is the honest trade for at-least-once
        delivery, and it is why the delivery record keeps the segment count.
        """
        segments = split_message(escape_html(message.text))
        if not segments:
            raise ChannelError("There is no text to send.", reason="empty_body", retryable=False)

        external_id = ""
        for index, segment in enumerate(segments):
            body = build_send_message(
                chat_id=message.chat_id,
                text=segment,
                # Only the first segment quotes the message being answered; the
                # rest are a continuation and quoting each one is noise.
                reply_to_external_id=message.reply_to_external_id if index == 0 else "",
            )
            sent = await self._client.send_message(body)
            if index == 0:
                external_id = str(sent.get("message_id", ""))

        return SendResult(external_message_id=external_id, segments=len(segments))

    async def signal_activity(self, chat_id: str) -> None:
        """Show the typing indicator. Best effort by design.

        Telegram clears it after about five seconds, so it says "your message
        was received", not "the answer is nearly ready". Failing to show it is
        never a reason to fail a turn.
        """
        try:
            await self._client.send_chat_action(chat_id, "typing")
        except Exception as failure:  # noqa: BLE001 - cosmetic, never fatal
            logger.debug("telegram.typing_failed", error=type(failure).__name__)

    # --- WebhookCapable ---------------------------------------------------

    async def register_webhook(
        self, *, url: str, secret_token: str, drop_pending_updates: bool = False
    ) -> None:
        await self._client.set_webhook(
            url=url,
            secret_token=secret_token,
            # Only what the platform acts on. A bot in a busy group otherwise
            # receives reactions and member changes, each of which becomes a
            # ledger row that says "ignored".
            allowed_updates=list(ALLOWED_UPDATE_TYPES),
            drop_pending_updates=drop_pending_updates,
        )

    async def unregister_webhook(self) -> None:
        await self._client.delete_webhook()

    async def fetch_updates(self, *, offset: int, timeout_seconds: int) -> list[dict[str, Any]]:
        """Long-poll for raw updates. Used by the development poller.

        Not part of `ChannelAdapter`: only a provider that offers pull-based
        ingestion has this, and putting it on the port would oblige every future
        channel to pretend it does too.
        """
        return await self._client.get_updates(
            offset=offset,
            timeout_seconds=timeout_seconds,
            allowed_updates=list(ALLOWED_UPDATE_TYPES),
        )

    async def webhook_status(self) -> WebhookStatus:
        info = await self._client.get_webhook_info()
        return WebhookStatus(
            # Masked here rather than by the caller: the secret segment must not
            # exist outside this module in a form anything can forget to hide.
            url=mask_webhook_url(str(info.get("url", ""))),
            pending_updates=int(info.get("pending_update_count", 0) or 0),
            last_error=str(info.get("last_error_message", "") or ""),
        )

    async def aclose(self) -> None:
        await self._client.aclose()


__all__ = ["ALLOWED_UPDATE_TYPES", "TelegramAdapter"]
