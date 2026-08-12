"""Run and run-node tables.

A run node is the unit of execution and the unit of idempotency. Every claim,
completion, and failure is a conditional UPDATE on `(status, lease_token)`, so a
duplicate job delivery, a stale worker, or a redelivered message can never
execute a terminal node twice.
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
from yuno.domain.enums import NodeType, RunNodeStatus, RunStatus, TriggerType, values


class WorkflowRun(Base, TimestampMixin):
    """One execution of a workflow version, or one agent test turn.

    A workflow run always references an immutable `workflow_versions` row, so it
    stays explainable after the draft moves on. `workflow_version_id` stays
    nullable for the agent test turn, which is a real durable run with a single
    agent node executed by exactly the same machinery.
    """

    __tablename__ = "workflow_runs"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({', '.join(repr(v) for v in values(RunStatus))})",
            name="status_valid",
        ),
        CheckConstraint(
            f"trigger_type IN ({', '.join(repr(v) for v in values(TriggerType))})",
            name="trigger_type_valid",
        ),
        CheckConstraint("node_execution_count >= 0", name="node_execution_count_non_negative"),
        # Every run is either a workflow run or an agent test turn.
        CheckConstraint(
            "workflow_version_id IS NOT NULL OR agent_id IS NOT NULL",
            name="run_has_a_source",
        ),
        Index("ix_workflow_runs_workspace_id_created_at", "workspace_id", "created_at"),
        Index("ix_workflow_runs_workspace_id_status", "workspace_id", "status"),
        Index("ix_workflow_runs_workflow_id_created_at", "workflow_id", "created_at"),
        # Supports the run-deadline sweeper.
        Index("ix_workflow_runs_status_deadline_at", "status", "deadline_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    workflow_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workflows.id", ondelete="SET NULL"), nullable=True
    )
    workflow_version_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True),
        ForeignKey("workflow_versions.id", ondelete="RESTRICT"),
        nullable=True,
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )

    trigger_type: Mapped[str] = mapped_column(String(32), nullable=False)
    trigger_ref: Mapped[str] = mapped_column(String(200), nullable=False, server_default=text("''"))
    input_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    output_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{RunStatus.PENDING.value}'")
    )
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # Set when a run is retried; points at the run this one replaces.
    retry_of_run_id: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)

    # Global safety bound from the definition's `limits`. Incremented atomically
    # as node executions are created, so parallel branches cannot together
    # overshoot the cap.
    node_execution_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    max_node_executions: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("50")
    )

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class RunNode(Base, TimestampMixin):
    """One node execution.

    Re-entering a node through a feedback edge creates a new row with the next
    `iteration` rather than overwriting prior output, so a rejected-and-revised
    branch keeps its full history.
    """

    __tablename__ = "run_nodes"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "node_key", "iteration", name="uq_run_nodes_run_id_node_key_iteration"
        ),
        CheckConstraint(
            f"status IN ({', '.join(repr(v) for v in values(RunNodeStatus))})",
            name="status_valid",
        ),
        CheckConstraint(
            f"node_type IN ({', '.join(repr(v) for v in values(NodeType))})",
            name="node_type_valid",
        ),
        CheckConstraint("attempt >= 0", name="attempt_non_negative"),
        CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        Index("ix_run_nodes_run_id_status", "run_id", "status"),
        # Supports the lease sweeper: find running nodes whose lease expired.
        Index("ix_run_nodes_lease_expires_at", "lease_expires_at"),
        Index("ix_run_nodes_status_available_at", "status", "available_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )

    node_key: Mapped[str] = mapped_column(String(64), nullable=False)
    node_type: Mapped[str] = mapped_column(String(32), nullable=False)
    iteration: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{RunNodeStatus.PENDING.value}'")
    )
    input_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    output_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # Policy snapshot taken when the node was created, so a run stays
    # explainable after the agent is edited.
    policy_snapshot_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("3"))
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    lease_token: Mapped[uuid.UUID | None] = mapped_column(PgUuid(as_uuid=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Stable across retries of this node execution, so a runtime adapter can
    # deduplicate and late completions can be ignored after a terminal commit.
    execution_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), nullable=False, default=new_id
    )

    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))


__all__ = ["RunNode", "WorkflowRun"]
