"""Long-term agent memory.

Every memory carries provenance (`source`, `source_run_id`, `source_node_id`) so
the UI can explain why a fact is in context, and is deletable by id.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from yuno.core.ids import new_id
from yuno.db.base import Base, PgUuid, TimestampMixin
from yuno.domain.enums import MemoryKind, MemoryScope, MemorySource, values


class Memory(Base, TimestampMixin):
    __tablename__ = "memories"
    __table_args__ = (
        CheckConstraint(
            f"scope IN ({', '.join(repr(v) for v in values(MemoryScope))})",
            name="scope_valid",
        ),
        CheckConstraint(
            f"kind IN ({', '.join(repr(v) for v in values(MemoryKind))})",
            name="kind_valid",
        ),
        CheckConstraint(
            f"source IN ({', '.join(repr(v) for v in values(MemorySource))})",
            name="source_valid",
        ),
        CheckConstraint("importance >= 0 AND importance <= 100", name="importance_range"),
        Index("ix_memories_agent_id_scope_created_at", "agent_id", "scope", "created_at"),
        Index("ix_memories_expires_at", "expires_at"),
        # Conversation and working memory are always fetched per thread.
        Index("ix_memories_agent_id_conversation_id", "agent_id", "conversation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )

    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_ref: Mapped[str] = mapped_column(String(120), nullable=False, server_default=text("''"))
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    importance: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    # The conversation thread this memory belongs to. Empty for agent-wide
    # facts, which apply regardless of who is talking.
    conversation_id: Mapped[str] = mapped_column(
        String(120), nullable=False, server_default=text("''")
    )
    # Pinned memories survive working-memory eviction and always win a place in
    # the context budget.
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    source: Mapped[str] = mapped_column(String(16), nullable=False)
    source_run_id: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)
    source_node_id: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)

    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


__all__ = ["Memory"]
