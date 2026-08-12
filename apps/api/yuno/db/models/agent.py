"""Agent and agent schedule tables."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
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
from yuno.domain.enums import AgentStatus, MisfirePolicy, RuntimeType, ScheduleKind, values


class Agent(Base, TimestampMixin, VersionMixin):
    """A persistent, configurable agent.

    Policy JSON columns hold the validated value objects from
    `yuno.domain.policies`. They never contain secret values - only secret
    *references*.
    """

    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_agents_workspace_id_slug"),
        CheckConstraint(
            f"status IN ({', '.join(repr(v) for v in values(AgentStatus))})",
            name="status_valid",
        ),
        CheckConstraint(
            f"runtime_type IN ({', '.join(repr(v) for v in values(RuntimeType))})",
            name="runtime_type_valid",
        ),
        CheckConstraint("temperature >= 0 AND temperature <= 2", name="temperature_range"),
        Index("ix_agents_workspace_id_status", "workspace_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )

    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{AgentStatus.ACTIVE.value}'")
    )

    runtime_type: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text(f"'{RuntimeType.OPENCLAW.value}'")
    )
    runtime_config_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    persona_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(
        String(128), nullable=False, server_default=text("'default'")
    )
    temperature: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("0.2"))

    tool_allowlist_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    memory_policy_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    guardrail_policy_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentSchedule(Base, TimestampMixin):
    """A durable trigger: cron, fixed interval, or a single future moment.

    This table holds the configuration and the cursor. The exactly-once
    guarantee lives on `schedule_occurrences`, whose unique
    `(schedule_id, scheduled_for)` constraint stops two pollers - or a restarted
    worker - from firing the same moment twice.

    `next_fire_at` is always UTC; cron expressions are evaluated in the
    schedule's own timezone so a DST shift moves the UTC instant while keeping
    the local wall-clock time the operator configured.
    """

    __tablename__ = "agent_schedules"
    __table_args__ = (
        CheckConstraint(
            f"misfire_policy IN ({', '.join(repr(v) for v in values(MisfirePolicy))})",
            name="misfire_policy_valid",
        ),
        CheckConstraint(
            f"kind IN ({', '.join(repr(v) for v in values(ScheduleKind))})",
            name="kind_valid",
        ),
        # Each kind needs exactly the field that describes it.
        CheckConstraint(
            "(kind <> 'cron' OR cron <> '')"
            " AND (kind <> 'interval' OR interval_seconds IS NOT NULL)"
            " AND (kind <> 'one_shot' OR run_at IS NOT NULL)",
            name="kind_has_its_setting",
        ),
        CheckConstraint(
            "interval_seconds IS NULL OR interval_seconds >= 30",
            name="interval_at_least_30s",
        ),
        # A schedule drives either an agent test turn or a workflow.
        CheckConstraint(
            "agent_id IS NOT NULL OR workflow_id IS NOT NULL", name="schedule_has_a_target"
        ),
        Index("ix_agent_schedules_due", "enabled", "next_fire_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    # Nullable since Milestone 3: a schedule may target a workflow instead.
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("agents.id", ondelete="CASCADE"), nullable=True
    )
    workflow_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUuid(as_uuid=True), ForeignKey("workflows.id", ondelete="CASCADE"), nullable=True
    )

    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{ScheduleKind.CRON.value}'")
    )
    cron: Mapped[str] = mapped_column(String(100), nullable=False, server_default=text("''"))
    interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, server_default=text("'UTC'"))
    input_template_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    misfire_policy: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text(f"'{MisfirePolicy.FIRE_ONCE.value}'")
    )

    next_fire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_fire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fire_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))


__all__ = ["Agent", "AgentSchedule"]
