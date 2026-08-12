"""Selecting a channel adapter from configuration.

One rule decides which adapter a process gets: a bot token means Telegram,
no token means the simulator. There is no third setting to get wrong and no way
to ask for the simulator while a real bot is configured.

Adapters are cached per process. They hold an HTTP connection pool, and building
one per outbound message would make every reply pay for a new TLS handshake.
"""

from __future__ import annotations

from yuno.channels.base import ChannelAdapter
from yuno.channels.simulated import SimulatedChannelAdapter
from yuno.channels.telegram.adapter import TelegramAdapter
from yuno.channels.telegram.client import TelegramClient
from yuno.channels.telegram.protocol import CHANNEL
from yuno.core.config import Settings
from yuno.core.errors import ValidationFailedError
from yuno.core.logging import get_logger

logger = get_logger("yuno.channels")

_ADAPTERS: dict[str, ChannelAdapter] = {}

KNOWN_CHANNELS: tuple[str, ...] = (CHANNEL,)


def build_channel_adapter(settings: Settings, channel: str = CHANNEL) -> ChannelAdapter:
    """Construct an adapter without caching it. Used by tests and the poller."""
    if channel != CHANNEL:
        raise ValidationFailedError(
            f"Unknown channel '{channel}'.",
            details={"channel": channel, "known": list(KNOWN_CHANNELS)},
        )

    if not settings.telegram_bot_token:
        return SimulatedChannelAdapter(CHANNEL)

    return TelegramAdapter(
        TelegramClient(
            token=settings.telegram_bot_token,
            base_url=settings.telegram_api_base_url,
            timeout_seconds=float(settings.telegram_timeout_seconds),
        )
    )


def get_channel_adapter(settings: Settings, channel: str = CHANNEL) -> ChannelAdapter:
    """The process-wide adapter for one channel."""
    cached = _ADAPTERS.get(channel)
    if cached is not None:
        return cached

    adapter = build_channel_adapter(settings, channel)
    _ADAPTERS[channel] = adapter
    logger.info(
        "channel.adapter_selected",
        channel=channel,
        adapter=type(adapter).__name__,
        simulated=isinstance(adapter, SimulatedChannelAdapter),
    )
    return adapter


async def close_channel_adapters() -> None:
    """Release every cached adapter's connection pool."""
    for adapter in list(_ADAPTERS.values()):
        await adapter.aclose()
    _ADAPTERS.clear()


def reset_channel_adapters() -> None:
    """Drop the cache without closing. For tests that patch configuration."""
    _ADAPTERS.clear()


__all__ = [
    "KNOWN_CHANNELS",
    "build_channel_adapter",
    "close_channel_adapters",
    "get_channel_adapter",
    "reset_channel_adapters",
]
