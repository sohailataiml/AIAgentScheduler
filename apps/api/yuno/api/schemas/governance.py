"""Schedule occurrence and guardrail decision API contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import Field

from yuno.api.schemas.base import ApiModel
from yuno.domain.enums import GuardrailDecision, GuardrailStage, OccurrenceStatus


class ScheduleOccurrenceRead(ApiModel):
    id: uuid.UUID
    schedule_id: uuid.UUID
    scheduled_for: datetime
    status: OccurrenceStatus
    attempt: int
    run_id: uuid.UUID | None = None
    started_at: datetime | None = None
    error_message: str | None = None
    created_at: datetime


class GuardrailDecisionRead(ApiModel):
    id: uuid.UUID
    agent_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    run_node_id: uuid.UUID | None = None
    stage: GuardrailStage
    decision: GuardrailDecision
    rule: str
    reason: str
    subject: str
    match_count: int
    content_hash: str = Field(
        description=(
            "SHA-256 of the content the rule fired on. The content itself is "
            "never stored, so the record cannot become the leak."
        )
    )
    policy_snapshot: dict[str, Any]
    correlation_id: str
    created_at: datetime


__all__ = ["GuardrailDecisionRead", "ScheduleOccurrenceRead"]
