"""External channel connections and inbound update records.

Two tables, and neither of them holds a credential:

* `channel_connections` is the durable record that a channel is wired up - which
  bot, which workflow answers it, which chats are allowed, how it is receiving
  updates, and when it was last active. The bot token itself stays in the
  process environment. A row here is configuration, not a secret, so it is safe
  to read back through the API.
* `channel_updates` is the inbound ledger. Every update Telegram hands over is
  recorded before anything acts on it, keyed by the provider's own update id.
  The unique constraint on that id is the entire deduplication story: a webhook
  Telegram retries, or an update a poller re-reads after a crash, loses the
  insert and creates no second run.

Rejected and ignored updates are recorded too. Without them an operator cannot
tell "the bot received nothing" from "the bot received it and refused it", and
that distinction is usually the whole question.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from yuno.core.ids import new_id
from yuno.db.base import JSONB, Base, PgUuid, TimestampMixin
from yuno.domain.enums import (
    ChannelKind,
    ChannelMode,
    ChannelStatus,
    ChannelUpdateStatus,
    values,
)


class ChannelConnection(Base, TimestampMixin):
    """One workspace's connection to one external channel."""

    __tablename__ = "channel_connections"
    __table_args__ = (
        # One connection per channel per workspace. Telegram allows one webhook
        # per bot, so a second row would only ever describe the same bot twice.
        UniqueConstraint(
            "workspace_id", "channel", name="uq_channel_connections_workspace_channel"
        ),
        CheckConstraint(
            f"channel IN ({', '.join(repr(v) for v in values(ChannelKind))})",
            name="channel_valid",
        ),
        CheckConstraint(
            f"status IN ({', '.join(repr(v) for v in values(ChannelStatus))})",
            name="status_valid",
        ),
        CheckConstraint(
            f"mode IN ({', '.join(repr(v) for v in values(ChannelMode))})",
            name="mode_valid",
        ),
        CheckConstraint("poll_offset >= 0", name="poll_offset_non_negative"),
        Index("ix_channel_connections_workspace_id", "workspace_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )

    channel: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text(f"'{ChannelKind.TELEGRAM.value}'")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{ChannelStatus.ACTIVE.value}'")
    )
    mode: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{ChannelMode.WEBHOOK.value}'")
    )

    # Provider identity, learned from `getMe`. Not a secret: a bot's username is
    # public by construction, and storing it lets the console name the bot.
    external_id: Mapped[str] = mapped_column(String(64), nullable=False, server_default=text("''"))
    display_name: Mapped[str] = mapped_column(
        String(120), nullable=False, server_default=text("''")
    )

    # What answers an inbound message. The workflow is authoritative; the agent
    # is recorded so the console can show which agent the bound workflow runs.
    default_workflow_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workflows.id", ondelete="SET NULL"), nullable=True
    )
    default_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )

    # Empty means "every chat", which is only reasonable locally. Stored as a
    # list of strings because Telegram chat ids exceed 32 bits.
    allowed_chat_ids: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )

    webhook_registered: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    webhook_url: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    """The registered URL with its secret segment already masked."""

    # The poller's cursor. In PostgreSQL rather than Redis so a flushed cache
    # cannot make the poller replay a day of updates.
    poll_offset: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))

    last_inbound_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_outbound_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ChannelUpdate(Base, TimestampMixin):
    """One inbound update from an external channel.

    Written before the platform acts on it, so the record of "we saw this"
    survives a crash that happens before the run exists.
    """

    __tablename__ = "channel_updates"
    __table_args__ = (
        # The deduplication guarantee. Telegram retries a webhook it believes
        # failed, and a restarted poller re-reads from its last committed
        # offset; both converge here and only the first insert wins.
        UniqueConstraint(
            "workspace_id",
            "channel",
            "external_update_id",
            name="uq_channel_updates_external_update_id",
        ),
        CheckConstraint(
            f"channel IN ({', '.join(repr(v) for v in values(ChannelKind))})",
            name="channel_valid",
        ),
        CheckConstraint(
            f"status IN ({', '.join(repr(v) for v in values(ChannelUpdateStatus))})",
            name="status_valid",
        ),
        Index("ix_channel_updates_workspace_id_received_at", "workspace_id", "received_at"),
        Index("ix_channel_updates_chat_id", "chat_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    connection_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True),
        ForeignKey("channel_connections.id", ondelete="SET NULL"),
        nullable=True,
    )

    channel: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text(f"'{ChannelKind.TELEGRAM.value}'")
    )
    external_update_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    chat_id: Mapped[str] = mapped_column(String(64), nullable=False, server_default=text("''"))
    external_message_id: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=text("''")
    )
    sender: Mapped[str] = mapped_column(String(120), nullable=False, server_default=text("''"))
    """Username or display name. Enough to follow a demo; never a phone number."""

    kind: Mapped[str] = mapped_column(String(32), nullable=False, server_default=text("'message'"))
    """Which member of the update was populated - `message`, `edited_message`, ..."""
    command: Mapped[str] = mapped_column(String(32), nullable=False, server_default=text("''"))

    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{ChannelUpdateStatus.ACCEPTED.value}'")
    )
    reason: Mapped[str] = mapped_column(String(64), nullable=False, server_default=text("''"))

    # Metadata only. The text itself lives on the run it started; attachments
    # are described (type, size, name) rather than downloaded.
    attachments: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    text_chars: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))

    run_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="SET NULL"), nullable=True
    )
    correlation_id: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=text("''")
    )
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


__all__ = ["ChannelConnection", "ChannelUpdate"]
