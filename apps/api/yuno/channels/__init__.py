"""External channels.

`base` defines the port; `telegram` implements it; `simulated` stands in when no
credential is configured. Nothing outside this package imports Telegram, which
is the same boundary `yuno.runtimes` draws around OpenClaw and for the same
reason: a second channel should be an addition, not a refactor.
"""

from __future__ import annotations

from yuno.channels.base import (
    Attachment,
    ChannelAdapter,
    ChannelError,
    ChannelHealth,
    ChannelRejected,
    ChannelUnavailable,
    InboundMessage,
    OutboundMessage,
    SendResult,
)
from yuno.channels.registry import (
    build_channel_adapter,
    close_channel_adapters,
    get_channel_adapter,
    reset_channel_adapters,
)

__all__ = [
    "Attachment",
    "ChannelAdapter",
    "ChannelError",
    "ChannelHealth",
    "ChannelRejected",
    "ChannelUnavailable",
    "InboundMessage",
    "OutboundMessage",
    "SendResult",
    "build_channel_adapter",
    "close_channel_adapters",
    "get_channel_adapter",
    "reset_channel_adapters",
]
