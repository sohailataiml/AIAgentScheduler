"""Workflow template API contracts."""

from __future__ import annotations

import uuid

from pydantic import Field

from yuno.api.schemas.base import ApiModel


class TemplateRead(ApiModel):
    """One installable template, with what installing it would do here."""

    slug: str
    name: str
    summary: str
    description: str
    category: str
    highlights: list[str] = Field(default_factory=list)
    agent_slugs: list[str] = Field(default_factory=list)
    node_count: int = 0
    installed: bool = False
    published: bool = False
    workflow_id: uuid.UUID | None = None
    agents_to_create: list[str] = Field(
        default_factory=list,
        description=(
            "Agents this workspace does not have yet. Any not listed here "
            "already exist and will be reused, not overwritten."
        ),
    )


class TemplateInstallResult(ApiModel):
    template_slug: str
    workflow_id: uuid.UUID
    workflow_slug: str
    version: int
    agents_created: list[str] = Field(default_factory=list)
    agents_reused: list[str] = Field(default_factory=list)


__all__ = ["TemplateInstallResult", "TemplateRead"]
