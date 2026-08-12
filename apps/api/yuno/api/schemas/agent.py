"""Agent API contracts."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import Field

from yuno.api.schemas.base import ApiModel
from yuno.domain.enums import AgentStatus, RuntimeType
from yuno.domain.policies import (
    GuardrailPolicy,
    MemoryPolicy,
    PersonaConfig,
    RuntimeConfig,
    Slug,
    ToolPolicy,
)


class AgentCreate(ApiModel):
    slug: Slug = Field(description="Stable, URL-safe identifier, unique per workspace.")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2_000)
    status: AgentStatus = AgentStatus.ACTIVE
    runtime_type: RuntimeType = RuntimeType.OPENCLAW

    persona: PersonaConfig
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
    tools: ToolPolicy = Field(default_factory=ToolPolicy)
    memory: MemoryPolicy = Field(default_factory=MemoryPolicy)
    guardrails: GuardrailPolicy = Field(default_factory=GuardrailPolicy)


class AgentUpdate(ApiModel):
    """Partial update. Omitted sections are left untouched.

    `version` implements optimistic concurrency: send the version you read, and
    a concurrent edit makes your write fail loudly instead of silently winning.
    """

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2_000)
    status: AgentStatus | None = None

    persona: PersonaConfig | None = None
    runtime: RuntimeConfig | None = None
    tools: ToolPolicy | None = None
    memory: MemoryPolicy | None = None
    guardrails: GuardrailPolicy | None = None

    version: int | None = Field(default=None, ge=1)


class AgentRead(ApiModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    slug: str
    name: str
    description: str
    status: AgentStatus
    runtime_type: RuntimeType

    persona: PersonaConfig
    runtime: RuntimeConfig
    tools: ToolPolicy
    memory: MemoryPolicy
    guardrails: GuardrailPolicy

    version: int
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None


class TestTurnRequest(ApiModel):
    """Run one turn against an agent, asynchronously."""

    input: str = Field(min_length=1, max_length=32_000)
    context: dict[str, str] = Field(
        default_factory=dict,
        max_length=20,
        description="Extra key/value context merged into the turn input.",
    )


class TestTurnAccepted(ApiModel):
    """202 response: the command was durably recorded and queued."""

    run_id: uuid.UUID
    run_node_id: uuid.UUID
    agent_id: uuid.UUID
    status: str
    correlation_id: str
    events_url: str = Field(description="SSE endpoint for this run's progress.")


__all__ = [
    "AgentCreate",
    "AgentRead",
    "AgentUpdate",
    "TestTurnAccepted",
    "TestTurnRequest",
]
