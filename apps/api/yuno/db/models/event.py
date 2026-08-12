"""Append-only event log.

`sequence` is a database-assigned BIGSERIAL and is the SSE frame id. A client
reconnects with `Last-Event-ID` and the endpoint replays straight from this
table, so Redis is only ever a wake-up hint.

Ordering guarantee: all events for one run are written by one holder of that
node's lease (or by the API before the run is enqueued), so within a run the
sequence is gap-free in commit order. Cross-run interleaving is irrelevant
because streams are scoped to a run.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from yuno.core.ids import new_id
from yuno.db.base import JSONB, Base, PgUuid


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_run_id_sequence", "run_id", "sequence"),
        Index("ix_events_workspace_id_sequence", "workspace_id", "sequence"),
        Index("ix_events_occurred_at", "occurred_at"),
    )

    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), nullable=False, unique=True, default=new_id
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=True
    )
    run_node_id: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)

    type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)

    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


__all__ = ["Event"]
