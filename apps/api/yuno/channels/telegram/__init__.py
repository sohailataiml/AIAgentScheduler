"""Telegram Bot API integration, pinned to Bot API 10.2 (14 July 2026).

Three layers, in the order a message passes through them:

* `protocol` - pure translation between Telegram's payloads and the port types.
* `client` - HTTP, timeouts, and status codes.
* `adapter` - the `ChannelAdapter` the platform actually depends on.

See `README.md` in this directory for the pinned wire contract and how to
re-verify it against a newer Bot API release.
"""

from __future__ import annotations

from yuno.channels.telegram.adapter import TelegramAdapter
from yuno.channels.telegram.client import TelegramClient
from yuno.channels.telegram.protocol import BOT_API_VERSION, CHANNEL

__all__ = ["BOT_API_VERSION", "CHANNEL", "TelegramAdapter", "TelegramClient"]
