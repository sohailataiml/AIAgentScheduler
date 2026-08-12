"""External channel API contracts.

No field here is a credential. The bot token lives in the process environment
and is never accepted, stored, or returned by this API - the console shows what
a connection *is*, not what it is authenticated with.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import Field

from yuno.api.schemas.base import ApiModel
from yuno.domain.enums import (
    ChannelKind,
    ChannelMode,
    ChannelOutputStatus,
    ChannelStatus,
    ChannelUpdateStatus,
)


class ChannelHealthRead(ApiModel):
    """Whether the provider would accept a message right now."""

    healthy: bool
    detail: str = ""
    simulated: bool = Field(
        default=False,
        description=(
            "True when no bot credential is configured. Messages are recorded "
            "and pass through the whole delivery path, but nothing is sent."
        ),
    )
    bot_username: str = ""
    api_version: str = ""
    webhook_url: str = Field(
        default="",
        description="Registered webhook URL with its secret segment masked.",
    )
    webhook_pending_updates: int = 0
    webhook_last_error: str = ""


class ChannelConnectionRead(ApiModel):
    id: uuid.UUID
    channel: ChannelKind
    status: ChannelStatus
    mode: ChannelMode
    display_name: str = ""
    external_id: str = ""
    default_workflow_id: uuid.UUID | None = None
    default_workflow_slug: str = ""
    default_agent_id: uuid.UUID | None = None
    allowed_chat_ids: list[str] = Field(default_factory=list)
    webhook_registered: bool = False
    webhook_url: str = ""
    last_inbound_at: datetime | None = None
    last_outbound_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime
    health: ChannelHealthRead | None = None
    pending_deliveries: int = 0
    failed_deliveries: int = 0


class ChannelConnectRequest(ApiModel):
    """Connect or reconfigure the workspace's channel.

    Deliberately has no token field. Accepting one over HTTP would put a
    credential in a request body, a log, and probably a browser history.
    """

    channel: ChannelKind = ChannelKind.TELEGRAM
    default_workflow_id: uuid.UUID | None = None
    default_agent_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Assign an agent instead of a workflow. A single-agent workflow is "
            "created and published for it, so the graph stays inspectable."
        ),
    )
    allowed_chat_ids: list[str] = Field(
        default_factory=list,
        description="Empty means every chat is accepted. Only sensible locally.",
    )
    mode: ChannelMode = ChannelMode.WEBHOOK
    register_webhook: bool = Field(
        default=False,
        description=(
            "Register the webhook with the provider as part of connecting. "
            "Requires a publicly reachable API_PUBLIC_URL and a webhook secret."
        ),
    )


class ChannelUpdateRequest(ApiModel):
    """Change one connection. Every field is optional; omitted means unchanged."""

    status: ChannelStatus | None = None
    default_workflow_id: uuid.UUID | None = None
    default_agent_id: uuid.UUID | None = None
    allowed_chat_ids: list[str] | None = None
    mode: ChannelMode | None = None


class WebhookRegistrationResult(ApiModel):
    registered: bool
    webhook_url: str = Field(description="With the secret segment masked.")
    detail: str = ""


class ChannelTestRequest(ApiModel):
    chat_id: str = Field(min_length=1, max_length=64)
    text: str = Field(default="Yuno is connected.", min_length=1, max_length=2000)


class ChannelTestResult(ApiModel):
    """A test message goes through the ordinary delivery path, so this is only
    an acknowledgement that it was queued - not proof that it arrived."""

    output_id: uuid.UUID
    queued: bool


class ChannelUpdateRead(ApiModel):
    """One row of the inbound ledger."""

    id: uuid.UUID
    channel: ChannelKind
    external_update_id: int
    chat_id: str
    sender: str
    kind: str
    command: str
    status: ChannelUpdateStatus
    reason: str
    attachments: int = 0
    text_chars: int = 0
    run_id: uuid.UUID | None = None
    received_at: datetime


class ChannelDeliveryRead(ApiModel):
    """One outbound message and where its delivery got to.

    Named apart from `run.ChannelOutputRead` deliberately. They read the same
    table, but the run view answers "what did this workflow decide to send" and
    this one answers "what is the delivery queue doing" - and two schemas with
    one name force every generated client to disambiguate them by module path.
    """

    id: uuid.UUID
    channel: ChannelKind
    destination: str
    body: str
    status: ChannelOutputStatus
    attempt: int = 0
    max_attempts: int = 5
    available_at: datetime | None = None
    sent_at: datetime | None = None
    error_message: str | None = None
    external_message_id: str = ""
    segments: int = 0
    simulated: bool = False
    run_id: uuid.UUID | None = None
    created_at: datetime


class ChannelOutputReplayResult(ApiModel):
    output_id: uuid.UUID
    replayed: bool = Field(description="False when the output was not in a replayable state.")


__all__ = [
    "ChannelConnectRequest",
    "ChannelConnectionRead",
    "ChannelDeliveryRead",
    "ChannelHealthRead",
    "ChannelOutputReplayResult",
    "ChannelTestRequest",
    "ChannelTestResult",
    "ChannelUpdateRead",
    "ChannelUpdateRequest",
    "WebhookRegistrationResult",
]
