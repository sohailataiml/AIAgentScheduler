"""Agent schedule API contracts.

`kind` decides which of `cron`, `intervalSeconds`, and `runAt` is required.
Cron remains the default and an existing cron payload is still valid unchanged,
so nothing that worked before this milestone stopped working.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import Field, model_validator

from yuno.api.schemas.base import ApiModel
from yuno.domain.enums import MisfirePolicy, ScheduleKind

MIN_INTERVAL_SECONDS = 30


class ScheduleCreate(ApiModel):
    kind: ScheduleKind = ScheduleKind.CRON
    cron: str = Field(
        default="",
        description="Five-field cron: minute hour day month weekday. Required for kind=cron.",
        examples=["0 9 * * 1-5"],
    )
    interval_seconds: int | None = Field(
        default=None,
        ge=MIN_INTERVAL_SECONDS,
        description="Required for kind=interval. Floored at 30s to bound scheduler load.",
    )
    run_at: datetime | None = Field(
        default=None, description="Required for kind=one_shot. The single instant to fire."
    )
    workflow_id: uuid.UUID | None = Field(
        default=None,
        description="Run this workflow instead of an agent test turn.",
    )
    timezone: str = Field(default="UTC", examples=["Europe/Berlin"])
    input_template: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    misfire_policy: MisfirePolicy = MisfirePolicy.FIRE_ONCE

    @model_validator(mode="after")
    def _kind_has_its_setting(self) -> ScheduleCreate:
        return _validate_kind(self)


class ScheduleUpdate(ApiModel):
    kind: ScheduleKind | None = None
    cron: str | None = None
    interval_seconds: int | None = Field(default=None, ge=MIN_INTERVAL_SECONDS)
    run_at: datetime | None = None
    workflow_id: uuid.UUID | None = None
    timezone: str | None = None
    input_template: dict[str, Any] | None = None
    enabled: bool | None = None
    misfire_policy: MisfirePolicy | None = None


class ScheduleRead(ApiModel):
    id: uuid.UUID
    agent_id: uuid.UUID | None = None
    workflow_id: uuid.UUID | None = None
    kind: ScheduleKind
    cron: str
    interval_seconds: int | None = None
    run_at: datetime | None = None
    timezone: str
    input_template: dict[str, Any]
    enabled: bool
    misfire_policy: MisfirePolicy
    next_fire_at: datetime | None
    last_fire_at: datetime | None
    fire_count: int
    created_at: datetime
    updated_at: datetime


def _validate_kind(payload: ScheduleCreate) -> ScheduleCreate:
    """Each kind needs exactly the field that describes it.

    Mirrors the database CHECK constraint, so an invalid schedule is refused
    with a readable 422 rather than an integrity error.
    """
    if payload.kind is ScheduleKind.CRON and not payload.cron.strip():
        raise ValueError("a cron schedule needs a cron expression")
    if payload.kind is ScheduleKind.INTERVAL and payload.interval_seconds is None:
        raise ValueError("an interval schedule needs intervalSeconds")
    if payload.kind is ScheduleKind.ONE_SHOT and payload.run_at is None:
        raise ValueError("a one-shot schedule needs runAt")
    return payload


__all__ = ["MIN_INTERVAL_SECONDS", "ScheduleCreate", "ScheduleRead", "ScheduleUpdate"]
