"""Durable messaging API contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import Field

from yuno.api.schemas.base import ApiModel
from yuno.domain.enums import MessageKind, MessageStatus, OutboxStatus


class DeliveryRead(ApiModel):
    """The delivery attempt stream for one message."""

    status: OutboxStatus
    attempt: int
    max_attempts: int
    available_at: datetime
    last_error: str | None = None
    delivered_at: datetime | None = None


class MessageRead(ApiModel):
    id: uuid.UUID
    workflow_run_id: uuid.UUID | None = None
    from_agent_id: uuid.UUID | None = None
    to_agent_id: uuid.UUID
    message_type: MessageKind
    subject: str
    payload: dict[str, Any]
    status: MessageStatus
    dedupe_key: str = Field(
        description="Stable across redeliveries; a retry of the same turn reuses it."
    )
    correlation_id: str
    delivery_attempts: int
    last_error: str | None = None
    delivered_at: datetime | None = None
    delivered_run_id: uuid.UUID | None = None
    created_at: datetime
    delivery: DeliveryRead | None = None


class DeadLetterRead(ApiModel):
    id: uuid.UUID
    message_id: uuid.UUID
    reason: str
    detail: str
    payload_snapshot: dict[str, Any]
    attempts: int
    failed_at: datetime
    replayed_at: datetime | None = None


class ReplayResult(ApiModel):
    """What a replay did. `replayed` is false when it had already been replayed."""

    dead_letter_id: uuid.UUID
    message_id: uuid.UUID
    replayed: bool


__all__ = ["DeadLetterRead", "DeliveryRead", "MessageRead", "ReplayResult"]
