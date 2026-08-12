"""The external-channel port.

The same shape as the `AgentRuntime` port and for the same reason: the platform
depends on this module, never on Telegram. Everything Telegram-specific - the
`update_id`, the 4096-character ceiling, `retry_after` - is translated inside
the adapter, so the delivery worker and the ingress service contain no provider
knowledge at all.

A channel is a *client of the platform*, not a shortcut into it. An inbound
message becomes a durable record and then a run; an outbound message becomes a
`channel_outputs` row and then, separately, a send. Neither direction has a path
that skips persistence.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from yuno.core.errors import YunoError


class ChannelError(YunoError):
    """A channel operation failed.

    `retryable` decides backoff versus dead-letter, and `retry_after_seconds`
    carries the provider's own instruction when it gave one - obeying it is the
    difference between recovering from a rate limit and being throttled harder.
    """

    code = "channel_error"
    http_status = 502

    def __init__(
        self,
        message: str,
        *,
        reason: str = "channel_error",
        retryable: bool = True,
        retry_after_seconds: float | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, details=details)
        self.reason = reason
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds


class ChannelUnavailable(ChannelError):
    """The provider could not be reached. Always worth another attempt."""

    code = "channel_unavailable"

    def __init__(self, message: str, **kwargs: Any) -> None:
        kwargs.setdefault("reason", "unavailable")
        kwargs.setdefault("retryable", True)
        super().__init__(message, **kwargs)


class ChannelRejected(ChannelError):
    """The provider understood the request and refused it.

    A blocked bot, a deleted chat, or a malformed payload. Retrying re-sends the
    same refusal, so these go straight to the dead-letter state.
    """

    code = "channel_rejected"

    def __init__(self, message: str, **kwargs: Any) -> None:
        kwargs.setdefault("reason", "rejected")
        kwargs.setdefault("retryable", False)
        super().__init__(message, **kwargs)


@dataclass(frozen=True, slots=True)
class Attachment:
    """What arrived alongside the text.

    Described, never fetched. V1 does not process media, and recording the
    metadata is what lets the transcript say "a 2 MB PDF was attached" instead
    of silently dropping it.
    """

    kind: str
    file_id: str = ""
    file_name: str = ""
    size_bytes: int = 0
    mime_type: str = ""

    def as_payload(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "fileName": self.file_name,
            "sizeBytes": self.size_bytes,
            "mimeType": self.mime_type,
        }


@dataclass(frozen=True, slots=True)
class InboundMessage:
    """One normalised inbound message, with no provider types left in it."""

    channel: str
    update_id: int
    chat_id: str
    text: str
    kind: str = "message"
    """Which member of the provider's update this came from."""
    external_message_id: str = ""
    sender: str = ""
    sender_id: str = ""
    command: str = ""
    """The leading `/command`, lowercased and without the `@botname` suffix."""
    arguments: str = ""
    """Whatever followed the command."""
    edited: bool = False
    attachments: Sequence[Attachment] = field(default_factory=tuple)
    received_at_unix: int = 0

    @property
    def is_command(self) -> bool:
        return bool(self.command)


@dataclass(frozen=True, slots=True)
class OutboundMessage:
    """One reply the platform owes a chat."""

    chat_id: str
    text: str
    reply_to_external_id: str = ""


@dataclass(frozen=True, slots=True)
class SendResult:
    """What the provider did with one outbound message."""

    external_message_id: str = ""
    segments: int = 1
    """A body over the provider's ceiling is split; this is how many it became."""
    simulated: bool = False
    """True when no credential was configured and the send was only recorded."""


@dataclass(frozen=True, slots=True)
class ChannelHealth:
    """Whether the channel could carry a message right now."""

    channel: str
    healthy: bool
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class WebhookStatus:
    """What the provider believes about this deployment's webhook."""

    url: str = ""
    """Already masked - the secret segment never leaves the adapter."""
    pending_updates: int = 0
    last_error: str = ""


@runtime_checkable
class WebhookCapable(Protocol):
    """Adapters whose provider pushes updates to a URL.

    Separate from `ChannelAdapter` because it is genuinely optional: the
    simulator has no webhook, and a future polling-only channel would not
    either. Callers check with `isinstance` rather than reaching past the port
    for a client the port deliberately hides.
    """

    async def register_webhook(
        self, *, url: str, secret_token: str, drop_pending_updates: bool = False
    ) -> None: ...

    async def unregister_webhook(self) -> None: ...

    async def webhook_status(self) -> WebhookStatus: ...


@runtime_checkable
class ChannelAdapter(Protocol):
    """Everything the platform needs from an external channel.

    Deliberately four methods. Anything larger would tempt callers to reach for
    provider features directly, and the point of the port is that they cannot.
    """

    @property
    def channel(self) -> str: ...

    async def health(self) -> ChannelHealth: ...

    async def send(self, message: OutboundMessage) -> SendResult:
        """Deliver one message. Raises `ChannelError` on failure."""
        ...

    async def signal_activity(self, chat_id: str) -> None:
        """Best-effort "the agent is working" hint. Never raises."""
        ...

    async def aclose(self) -> None: ...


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
    "WebhookCapable",
    "WebhookStatus",
]
