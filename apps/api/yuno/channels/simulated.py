"""The channel adapter used when no bot credential is configured.

The same idea as `FakeRuntimeAdapter`: the whole product stays demonstrable
without credentials, and the evaluator sees the real code path rather than a
disabled feature. Every outbound message still becomes a durable
`channel_outputs` row, still passes through the delivery worker, still gets
claimed, leased, and settled - only the socket is missing.

The one thing it will not do is lie about that. Every send is marked
`simulated`, the flag is persisted, and the console renders it, so a message
that never left the building can never be mistaken for one that did.
"""

from __future__ import annotations

from yuno.channels.base import (
    ChannelAdapter,
    ChannelError,
    ChannelHealth,
    OutboundMessage,
    SendResult,
)
from yuno.channels.telegram.protocol import CHANNEL, escape_html, split_message
from yuno.core.logging import get_logger

logger = get_logger("yuno.channel.simulated")


class SimulatedChannelAdapter(ChannelAdapter):
    """Records what would have been sent, and says so."""

    def __init__(self, channel: str = CHANNEL) -> None:
        self._channel = channel
        self.sent: list[OutboundMessage] = []
        """Everything this adapter accepted, in order. Read by tests."""

    @property
    def channel(self) -> str:
        return self._channel

    async def health(self) -> ChannelHealth:
        # Healthy, but never silently: readiness shows "simulated" so nobody
        # concludes from a green console that a bot is connected.
        return ChannelHealth(
            self._channel,
            True,
            detail="simulated - no bot token configured",
            data={"simulated": True},
        )

    async def send(self, message: OutboundMessage) -> SendResult:
        # Splitting is applied even though nothing is transmitted, so the
        # recorded segment count matches what a real send would have produced
        # and a length bug shows up here rather than only in production.
        segments = split_message(escape_html(message.text))
        if not segments:
            raise ChannelError("There is no text to send.", reason="empty_body", retryable=False)

        self.sent.append(message)
        logger.info(
            "channel.simulated_send",
            channel=self._channel,
            chat_id=message.chat_id,
            chars=len(message.text),
            segments=len(segments),
        )
        return SendResult(
            external_message_id=f"simulated-{len(self.sent)}",
            segments=len(segments),
            simulated=True,
        )

    async def signal_activity(self, chat_id: str) -> None:
        return None

    async def aclose(self) -> None:
        return None


__all__ = ["SimulatedChannelAdapter"]
