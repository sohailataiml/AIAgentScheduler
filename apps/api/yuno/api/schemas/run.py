"""Run, node, and event API contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import Field

from yuno.api.schemas.base import ApiModel
from yuno.domain.enums import (
    ChannelOutputStatus,
    EdgeResolution,
    NodeType,
    RunNodeStatus,
    RunStatus,
    TriggerType,
)
from yuno.domain.workflow import WorkflowDefinition


class RunNodeRead(ApiModel):
    id: uuid.UUID
    run_id: uuid.UUID
    agent_id: uuid.UUID | None
    node_key: str
    node_type: NodeType
    iteration: int
    status: RunNodeStatus

    input: dict[str, Any] = Field(alias="input")
    output: dict[str, Any]

    attempt: int
    max_attempts: int
    available_at: datetime | None = None

    queued_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None

    error_code: str | None = None
    error_message: str | None = None

    input_tokens: int
    output_tokens: int


class RunEdgeRead(ApiModel):
    """One edge resolution. `skipped` is how a declined branch is recorded."""

    edge_id: str
    source_key: str
    target_key: str
    source_iteration: int
    target_iteration: int
    resolution: EdgeResolution
    source_run_node_id: uuid.UUID | None = None


class RunLoopRead(ApiModel):
    loop_key: str
    iteration: int
    max_iterations: int


class ChannelOutputRead(ApiModel):
    """An outbound message a workflow produced, and how its delivery went."""

    id: uuid.UUID
    run_node_id: uuid.UUID | None = None
    channel: str
    destination: str
    body: str
    status: ChannelOutputStatus
    sent_at: datetime | None = None
    attempt: int = 0
    max_attempts: int = 5
    error_message: str | None = None
    external_message_id: str = ""
    segments: int = 0
    simulated: bool = Field(
        default=False,
        description=(
            "Recorded but not transmitted, because no bot credential is "
            "configured. Never inferred - a simulated send cannot be mistaken "
            "for a real one."
        ),
    )


class RunRead(ApiModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    agent_id: uuid.UUID | None
    workflow_id: uuid.UUID | None = None
    workflow_version_id: uuid.UUID | None
    trigger_type: TriggerType
    trigger_ref: str
    status: RunStatus

    input: dict[str, Any]
    output: dict[str, Any]

    correlation_id: str
    retry_of_run_id: uuid.UUID | None = None

    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    cancel_requested_at: datetime | None = None

    error_code: str | None = None
    error_message: str | None = None


class RunDetail(RunRead):
    """A run plus everything the graph overlay needs to render it."""

    nodes: list[RunNodeRead]
    edges: list[RunEdgeRead] = Field(default_factory=list)
    loops: list[RunLoopRead] = Field(default_factory=list)
    channel_outputs: list[ChannelOutputRead] = Field(default_factory=list)
    definition: WorkflowDefinition | None = Field(
        default=None,
        description="The immutable graph this run executed, for the overlay.",
    )
    workflow_version: int | None = None
    workflow_slug: str | None = None


class EventRead(ApiModel):
    """One durable event. `sequence` is the SSE frame id used for replay."""

    sequence: int
    id: uuid.UUID
    type: str
    run_id: uuid.UUID | None
    run_node_id: uuid.UUID | None
    agent_id: uuid.UUID | None
    payload: dict[str, Any]
    correlation_id: str
    occurred_at: datetime


class CancelAccepted(ApiModel):
    run_id: uuid.UUID
    cancel_requested: bool = Field(
        description="False when the run had already reached a terminal state."
    )
    status: RunStatus


__all__ = [
    "CancelAccepted",
    "EventRead",
    "RunDetail",
    "RunNodeRead",
    "RunRead",
]
