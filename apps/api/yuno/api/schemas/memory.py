"""Memory API contracts."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import Field

from yuno.api.schemas.base import ApiModel
from yuno.domain.enums import MemoryKind, MemoryScope, MemorySource


class MemoryCreate(ApiModel):
    scope: MemoryScope = MemoryScope.AGENT
    scope_ref: str = Field(default="", max_length=120)
    conversation_id: str = Field(
        default="",
        max_length=120,
        description="Thread this memory belongs to. Empty means every thread.",
    )
    kind: MemoryKind = MemoryKind.FACT
    content: str = Field(min_length=1, max_length=8_000)
    importance: int = Field(default=0, ge=0, le=100)
    pinned: bool = Field(
        default=False,
        description="Pinned memories are selected first and survive budget truncation.",
    )
    expires_at: datetime | None = None


class MemoryRead(ApiModel):
    id: uuid.UUID
    agent_id: uuid.UUID
    scope: MemoryScope
    scope_ref: str
    conversation_id: str
    kind: MemoryKind
    content: str
    importance: int
    pinned: bool
    source: MemorySource
    source_run_id: uuid.UUID | None = None
    source_node_id: uuid.UUID | None = None
    expires_at: datetime | None = None
    created_at: datetime


class ConversationSummaryRead(ApiModel):
    id: uuid.UUID
    agent_id: uuid.UUID
    conversation_id: str
    summary: str
    message_count: int = Field(description="Working entries still held verbatim.")
    covered_through_sequence: int = Field(
        description="Entries folded into this summary so far. Never decreases."
    )
    last_summarised_at: datetime | None = None
    updated_at: datetime


__all__ = ["ConversationSummaryRead", "MemoryCreate", "MemoryRead"]
