"""Operations dashboard API contracts."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import Field

from yuno.api.schemas.base import ApiModel


class ActiveRunRead(ApiModel):
    run_id: uuid.UUID
    workflow_id: uuid.UUID | None = None
    status: str
    trigger_type: str
    correlation_id: str
    current_node: str = ""
    current_node_status: str = ""
    agent_name: str = ""
    started_at: datetime | None = None
    created_at: datetime


class UpcomingOccurrenceRead(ApiModel):
    schedule_id: uuid.UUID
    occurrence_id: uuid.UUID
    scheduled_for: datetime
    agent_name: str = ""


class QueueDepthRead(ApiModel):
    name: str
    depth: int = 0
    oldest_age_seconds: float = 0.0
    available: bool = Field(
        default=True,
        description="False when Redis could not be read. Zero and unknown are not the same.",
    )


class WorkerLivenessRead(ApiModel):
    name: str
    alive: bool
    detail: str = ""


class OperationsSnapshotRead(ApiModel):
    """One pass over the platform's live state."""

    generated_at: datetime

    runs_by_status: dict[str, int] = Field(default_factory=dict)
    active_runs: list[ActiveRunRead] = Field(default_factory=list)
    nodes_running: int = 0
    nodes_queued: int = 0
    nodes_retrying: int = 0

    messages_pending: int = 0
    outbox_by_status: dict[str, int] = Field(default_factory=dict)
    dead_letters: int = 0

    channel_outputs_by_status: dict[str, int] = Field(default_factory=dict)
    channel_updates_recent: int = 0
    channel_updates_rejected: int = 0

    schedules_enabled: int = 0
    upcoming: list[UpcomingOccurrenceRead] = Field(default_factory=list)

    agents_active: int = 0
    memories: int = 0
    guardrail_denials: int = 0
    guardrail_redactions: int = 0

    runs_recent: int = 0
    runs_failed_recent: int = 0
    input_tokens_recent: int = 0
    output_tokens_recent: int = 0
    tool_calls_recent: int = 0
    avg_node_latency_ms: int = 0

    queues: list[QueueDepthRead] = Field(default_factory=list)
    workers: list[WorkerLivenessRead] = Field(default_factory=list)


__all__ = [
    "ActiveRunRead",
    "OperationsSnapshotRead",
    "QueueDepthRead",
    "UpcomingOccurrenceRead",
    "WorkerLivenessRead",
]
