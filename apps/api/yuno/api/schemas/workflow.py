"""Workflow API contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from yuno.api.schemas.base import ApiModel
from yuno.domain.enums import WorkflowStatus, WorkflowVersionStatus
from yuno.domain.policies import Slug
from yuno.domain.workflow import WorkflowDefinition


class WorkflowCreate(ApiModel):
    slug: Slug = Field(description="Stable, URL-safe identifier, unique per workspace.")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2_000)
    definition: WorkflowDefinition = Field(
        default_factory=WorkflowDefinition,
        description="Starting draft. May be empty or invalid; only publishing validates.",
    )


class WorkflowUpdate(ApiModel):
    """Partial draft update. Omitted sections are left untouched."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2_000)
    definition: WorkflowDefinition | None = None
    version: int | None = Field(
        default=None,
        ge=1,
        description="Optimistic concurrency token. A stale value is rejected with 409.",
    )


class WorkflowVersionRead(ApiModel):
    id: uuid.UUID
    workflow_id: uuid.UUID
    version: int
    status: WorkflowVersionStatus
    definition: WorkflowDefinition
    definition_hash: str
    created_by: str
    notes: str
    created_at: datetime


class WorkflowVersionSummary(ApiModel):
    """A published version without its graph, for listings."""

    id: uuid.UUID
    version: int
    status: WorkflowVersionStatus
    definition_hash: str
    created_by: str
    notes: str
    created_at: datetime


class WorkflowRead(ApiModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    slug: str
    name: str
    description: str
    status: WorkflowStatus

    draft: WorkflowDefinition
    published_version_id: uuid.UUID | None = None
    latest_version: int
    has_unpublished_changes: bool = Field(
        description="True when the draft differs from the published version."
    )

    version: int = Field(description="Optimistic concurrency token for the draft.")
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None


class WorkflowDetail(WorkflowRead):
    published: WorkflowVersionRead | None = None
    versions: list[WorkflowVersionSummary] = Field(default_factory=list)


class ValidationIssueRead(ApiModel):
    """One problem, addressed to the node or edge that owns it."""

    code: str
    message: str
    severity: Literal["error", "warning"]
    node_id: str | None = None
    edge_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class ValidationRead(ApiModel):
    valid: bool
    issues: list[ValidationIssueRead] = Field(default_factory=list)


class ValidateRequest(ApiModel):
    """Validate a candidate graph without saving it.

    The editor sends the on-canvas definition so it can show problems before the
    draft is even saved; omitting it validates the stored draft.
    """

    definition: WorkflowDefinition | None = None


class PublishRequest(ApiModel):
    notes: str = Field(default="", max_length=1_000)


class PublishResponse(ApiModel):
    workflow_id: uuid.UUID
    version: WorkflowVersionRead
    created: bool = Field(
        description="False when the draft was unchanged and the existing version stands."
    )


class StartRunRequest(ApiModel):
    input: str = Field(min_length=1, max_length=32_000)
    context: dict[str, str] = Field(default_factory=dict, max_length=20)


class RunAccepted(ApiModel):
    """202 response: the run was durably recorded and its trigger queued."""

    run_id: uuid.UUID
    workflow_id: uuid.UUID
    workflow_version_id: uuid.UUID
    version: int
    status: str
    correlation_id: str
    events_url: str


__all__ = [
    "PublishRequest",
    "PublishResponse",
    "RunAccepted",
    "StartRunRequest",
    "ValidateRequest",
    "ValidationIssueRead",
    "ValidationRead",
    "WorkflowCreate",
    "WorkflowDetail",
    "WorkflowRead",
    "WorkflowUpdate",
    "WorkflowVersionRead",
    "WorkflowVersionSummary",
]
