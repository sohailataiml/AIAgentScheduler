"""Workflow identity, immutable versions, and per-run graph bookkeeping.

A `Workflow` is stable identity plus an editable draft. Publishing snapshots the
draft into a `WorkflowVersion`, which is never mutated afterwards - every run
references one, so a run stays explainable after the draft moves on.

`RunEdge` and `RunLoopCounter` are the executor's durable working set: which
edges have resolved for which iteration, and how many times each bounded loop
has been re-entered. Keeping both in PostgreSQL is what lets a worker crash
mid-graph and another pick the run up exactly where it stopped.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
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
from yuno.db.base import JSONB, Base, PgUuid, TimestampMixin, VersionMixin
from yuno.domain.enums import (
    ChannelOutputStatus,
    EdgeResolution,
    WorkflowStatus,
    WorkflowVersionStatus,
    values,
)


class Workflow(Base, TimestampMixin, VersionMixin):
    """Stable identity plus the editable draft graph."""

    __tablename__ = "workflows"
    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_workflows_workspace_id_slug"),
        CheckConstraint(
            f"status IN ({', '.join(repr(v) for v in values(WorkflowStatus))})",
            name="status_valid",
        ),
        Index("ix_workflows_workspace_id_status", "workspace_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )

    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{WorkflowStatus.ACTIVE.value}'")
    )

    draft_definition_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # Nullable until the first publish; always points at a version of this workflow.
    published_version_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), nullable=True
    )
    latest_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkflowVersion(Base, TimestampMixin):
    """An immutable published graph. Runs always reference one of these."""

    __tablename__ = "workflow_versions"
    __table_args__ = (
        UniqueConstraint("workflow_id", "version", name="uq_workflow_versions_workflow_id_version"),
        CheckConstraint(
            f"status IN ({', '.join(repr(v) for v in values(WorkflowVersionStatus))})",
            name="status_valid",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index("ix_workflow_versions_workspace_id_created_at", "workspace_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workflows.id", ondelete="CASCADE"), nullable=False
    )

    version: Mapped[int] = mapped_column(Integer, nullable=False)
    definition_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=text(f"'{WorkflowVersionStatus.PUBLISHED.value}'"),
    )
    created_by: Mapped[str] = mapped_column(String(120), nullable=False, server_default=text("''"))
    notes: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    # Digest of the definition, so republishing an unchanged draft is detectable.
    definition_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class RunEdge(Base, TimestampMixin):
    """One edge traversal.

    Keyed by the *source* execution that decided it, not by the target: an edge
    leaving a bounded loop is traversed once per lap, but its target outside the
    loop always executes at iteration 0. Keying by the target would make the
    second lap collide with the first and silently drop the decision that
    actually lets the run finish.

    The unique constraint is also the concurrency control: two workers finishing
    sibling branches cannot both decide a merge is ready, and a redelivered job
    re-derives the same row instead of adding another.
    """

    __tablename__ = "run_edges"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "edge_id",
            "source_iteration",
            name="uq_run_edges_run_id_edge_id_source_iteration",
        ),
        CheckConstraint(
            f"resolution IN ({', '.join(repr(v) for v in values(EdgeResolution))})",
            name="resolution_valid",
        ),
        Index(
            "ix_run_edges_run_id_target_key_target_iteration",
            "run_id",
            "target_key",
            "target_iteration",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False
    )

    edge_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_key: Mapped[str] = mapped_column(String(64), nullable=False)
    target_key: Mapped[str] = mapped_column(String(64), nullable=False)
    source_iteration: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    target_iteration: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    resolution: Mapped[str] = mapped_column(String(16), nullable=False)
    # The node execution that resolved this edge, for tracing.
    source_run_node_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), nullable=True
    )


class RunLoopCounter(Base, TimestampMixin):
    """How many times a bounded feedback loop has been re-entered in one run."""

    __tablename__ = "run_loop_counters"
    __table_args__ = (
        UniqueConstraint("run_id", "loop_key", name="uq_run_loop_counters_run_id_loop_key"),
        CheckConstraint("iteration >= 0", name="iteration_non_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False
    )

    loop_key: Mapped[str] = mapped_column(String(200), nullable=False)
    iteration: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    max_iterations: Mapped[int] = mapped_column(Integer, nullable=False)


class ChannelOutput(Base, TimestampMixin):
    """An outbound message the platform owes an external channel.

    This is both the record and the delivery state machine, because splitting
    them the way `agent_messages`/`outbox_messages` are split would buy nothing:
    there is exactly one attempt stream per outbound message and the body is
    never rewritten.

    The invariant that matters is ordering. The row is written in the same
    transaction as the node execution that produced it, and the send happens
    afterwards, from a worker, outside any transaction. Telegram being down
    therefore delays a reply; it cannot lose one.
    """

    __tablename__ = "channel_outputs"
    __table_args__ = (
        UniqueConstraint("run_id", "run_node_id", name="uq_channel_outputs_run_id_run_node_id"),
        # Replies that belong to no node - a `/help` answer, a refusal - carry a
        # dedupe key derived from the inbound update instead, so a redelivered
        # webhook cannot produce a second reply.
        UniqueConstraint("workspace_id", "dedupe_key", name="uq_channel_outputs_dedupe_key"),
        CheckConstraint(
            f"status IN ({', '.join(repr(v) for v in values(ChannelOutputStatus))})",
            name="status_valid",
        ),
        CheckConstraint("attempt >= 0", name="attempt_non_negative"),
        CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        Index("ix_channel_outputs_status_created_at", "status", "created_at"),
        Index("ix_channel_outputs_claimable", "status", "available_at"),
        Index("ix_channel_outputs_lease_expires_at", "lease_expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    # Nullable since Milestone 5: a command reply or a refusal is owed to a chat
    # without any run having been started.
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=True
    )
    run_node_id: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)

    channel: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'telegram'")
    )
    destination: Mapped[str] = mapped_column(String(120), nullable=False, server_default=text("''"))
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{ChannelOutputStatus.PENDING.value}'")
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # --- delivery state ---------------------------------------------------
    dedupe_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("5"))
    lease_owner: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # What the provider called the message it accepted. Proof of delivery that
    # an operator can paste into a support conversation.
    external_message_id: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=text("''")
    )
    reply_to_external_id: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=text("''")
    )
    segments: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    """How many provider messages this body became after length splitting."""
    simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    """True when no bot credential was configured and the send was recorded
    rather than performed. Never inferred later - the demo must not be able to
    pass itself off as a real delivery."""


__all__ = [
    "ChannelOutput",
    "RunEdge",
    "RunLoopCounter",
    "Workflow",
    "WorkflowVersion",
]
