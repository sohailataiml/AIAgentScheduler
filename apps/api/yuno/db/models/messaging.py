"""Durable agent-to-agent messaging.

Three tables, one job each:

* `agent_messages` is the message itself - the durable fact that agent A said
  something to agent B. It is written in the same transaction as the node
  execution that produced it, so a crash between "the turn succeeded" and "the
  message exists" is impossible.
* `outbox_messages` is one delivery attempt stream for that message: the lease,
  the attempt counter, and when it may next be tried. Splitting it from the
  message means retry bookkeeping never rewrites the message body.
* `dead_letters` records a message that exhausted its attempts, with a snapshot
  of what was being delivered, so an operator can inspect and replay it.

Delivery is at least once. The consumer deduplicates on `dedupe_key`, so a
redelivered message converges on the same durable outcome instead of producing
a second effect.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from yuno.core.ids import new_id
from yuno.db.base import JSONB, Base, PgUuid, TimestampMixin
from yuno.domain.enums import (
    MessageKind,
    MessageStatus,
    OutboxStatus,
    values,
)


class AgentMessage(Base, TimestampMixin):
    """One durable message from one agent to another."""

    __tablename__ = "agent_messages"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({', '.join(repr(v) for v in values(MessageStatus))})",
            name="status_valid",
        ),
        CheckConstraint(
            f"message_type IN ({', '.join(repr(v) for v in values(MessageKind))})",
            name="message_type_valid",
        ),
        CheckConstraint("delivery_attempts >= 0", name="delivery_attempts_non_negative"),
        # The sender decides this key, so re-running the same node execution
        # produces the same key and cannot create a second message.
        UniqueConstraint("workspace_id", "dedupe_key", name="uq_agent_messages_dedupe_key"),
        Index("ix_agent_messages_run_id_created_at", "workflow_run_id", "created_at"),
        Index("ix_agent_messages_to_agent_id_status", "to_agent_id", "status"),
        Index("ix_agent_messages_workspace_id_created_at", "workspace_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    workflow_run_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=True
    )
    from_execution_id: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)
    from_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    to_agent_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )

    message_type: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{MessageKind.TASK.value}'")
    )
    subject: Mapped[str] = mapped_column(String(200), nullable=False, server_default=text("''"))
    payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{MessageStatus.PENDING.value}'")
    )

    # Stable across redeliveries of the same logical message.
    dedupe_key: Mapped[str] = mapped_column(String(200), nullable=False)
    # Chain identifiers so a Telegram update -> run -> node -> message -> reply
    # can be followed end to end in logs and traces.
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    causation_id: Mapped[str] = mapped_column(String(64), nullable=False, server_default=text("''"))

    delivery_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The run the recipient started because of this message, once delivered.
    delivered_run_id: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)


class OutboxMessage(Base, TimestampMixin):
    """The delivery attempt stream for one message.

    A worker claims it with a conditional UPDATE that names the current status
    and sets a lease. A crashed worker leaves an expired lease that the recovery
    sweep returns to `pending`, so no message is stranded and none is delivered
    by two workers at once.
    """

    __tablename__ = "outbox_messages"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({', '.join(repr(v) for v in values(OutboxStatus))})",
            name="status_valid",
        ),
        CheckConstraint("attempt >= 0", name="attempt_non_negative"),
        CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        # One outbox entry per message: attempts are counted here, not by
        # inserting more rows.
        UniqueConstraint("message_id", name="uq_outbox_messages_message_id"),
        Index("ix_outbox_messages_claimable", "status", "available_at"),
        Index("ix_outbox_messages_lease_expires_at", "lease_expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("agent_messages.id", ondelete="CASCADE"), nullable=False
    )

    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{OutboxStatus.PENDING.value}'")
    )
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("5"))

    lease_owner: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DeadLetter(Base, TimestampMixin):
    """A message that exhausted its delivery attempts.

    The payload snapshot is kept alongside the reason so an operator can see
    exactly what failed without reconstructing it from a message that may since
    have been replayed.
    """

    __tablename__ = "dead_letters"
    __table_args__ = (
        UniqueConstraint("message_id", name="uq_dead_letters_message_id"),
        Index("ix_dead_letters_workspace_id_failed_at", "workspace_id", "failed_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("agent_messages.id", ondelete="CASCADE"), nullable=False
    )

    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    payload_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    failed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    replayed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


__all__ = ["AgentMessage", "DeadLetter", "OutboxMessage"]
