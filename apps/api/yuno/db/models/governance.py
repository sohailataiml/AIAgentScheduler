"""Scheduling occurrences, rolling summaries, and guardrail decisions.

Three small tables that share one property: they are the durable record of
something the platform decided, kept so the decision can be audited later.

* `schedule_occurrences` makes a firing a first-class row. The unique
  `(schedule_id, scheduled_for)` constraint is what stops two pollers, or a
  restarted worker, from firing the same minute twice.
* `conversation_summaries` holds the rolling summary for one conversation, with
  the message watermark it covers, so summarisation is resumable and never
  double-counts.
* `guardrail_decisions` records every block and redaction with the policy
  snapshot that produced it, because "the guardrail fired" is only useful if you
  can see which rule and on what.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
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
    GuardrailDecision,
    GuardrailStage,
    OccurrenceStatus,
    values,
)


class ScheduleOccurrence(Base, TimestampMixin):
    """One firing of one schedule."""

    __tablename__ = "schedule_occurrences"
    __table_args__ = (
        # The exactly-once guarantee. Two concurrent pollers both compute the
        # same `scheduled_for`; only one insert survives.
        UniqueConstraint(
            "schedule_id", "scheduled_for", name="uq_schedule_occurrences_schedule_id_scheduled_for"
        ),
        CheckConstraint(
            f"status IN ({', '.join(repr(v) for v in values(OccurrenceStatus))})",
            name="status_valid",
        ),
        CheckConstraint("attempt >= 0", name="attempt_non_negative"),
        Index("ix_schedule_occurrences_claimable", "status", "scheduled_for"),
        Index("ix_schedule_occurrences_lease_expires_at", "lease_expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    schedule_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("agent_schedules.id", ondelete="CASCADE"), nullable=False
    )

    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{OccurrenceStatus.PENDING.value}'")
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    lease_owner: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # The run this occurrence started, once it has started one.
    run_id: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class ConversationSummary(Base, TimestampMixin):
    """The rolling summary of one conversation for one agent.

    `covered_through_sequence` is the event-log watermark the summary already
    accounts for, so a later pass summarises only what is new.
    """

    __tablename__ = "conversation_summaries"
    __table_args__ = (
        UniqueConstraint(
            "agent_id", "conversation_id", name="uq_conversation_summaries_agent_conversation"
        ),
        CheckConstraint("message_count >= 0", name="message_count_non_negative"),
        Index("ix_conversation_summaries_workspace_id_updated_at", "workspace_id", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=False
    )

    conversation_id: Mapped[str] = mapped_column(String(120), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    message_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    covered_through_sequence: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    last_summarised_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class GuardrailDecisionRecord(Base, TimestampMixin):
    """One guardrail outcome, with the policy snapshot that produced it."""

    __tablename__ = "guardrail_decisions"
    __table_args__ = (
        CheckConstraint(
            f"stage IN ({', '.join(repr(v) for v in values(GuardrailStage))})",
            name="stage_valid",
        ),
        CheckConstraint(
            f"decision IN ({', '.join(repr(v) for v in values(GuardrailDecision))})",
            name="decision_valid",
        ),
        Index("ix_guardrail_decisions_workspace_id_created_at", "workspace_id", "created_at"),
        Index("ix_guardrail_decisions_run_id", "run_id"),
        Index("ix_guardrail_decisions_agent_id_stage", "agent_id", "stage"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=True
    )
    run_node_id: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)

    stage: Mapped[str] = mapped_column(String(24), nullable=False)
    decision: Mapped[str] = mapped_column(String(24), nullable=False)
    rule: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))

    # Never the offending value itself: a hash and a count, so an audit can
    # confirm what happened without the record becoming the leak.
    subject: Mapped[str] = mapped_column(String(64), nullable=False, server_default=text("''"))
    match_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, server_default=text("''"))
    policy_snapshot_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    correlation_id: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=text("''")
    )


__all__ = ["ConversationSummary", "GuardrailDecisionRecord", "ScheduleOccurrence"]
