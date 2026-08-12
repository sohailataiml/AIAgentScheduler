"""Workflow template endpoints.

Browse the catalogue, then install one. Installing creates the agents, writes
the graph, and publishes it, so the workflow is runnable the moment the call
returns - there is no second step an evaluator has to discover.
"""

from __future__ import annotations

from fastapi import APIRouter, status

from yuno.api.deps import SessionDep, WorkspaceIdDep
from yuno.api.schemas.template import (
    TemplateInstallResult,
    TemplateRead,
)
from yuno.core.errors import NotFoundError
from yuno.db.repositories.agent import AgentRepository
from yuno.db.repositories.workflow import WorkflowRepository
from yuno.domain.templates import TEMPLATES, TEMPLATES_BY_SLUG
from yuno.services.template_install import TemplateInstaller

router = APIRouter(tags=["templates"])


@router.get(
    "/workflow-templates",
    response_model=list[TemplateRead],
    summary="List installable workflow templates",
)
async def list_templates(session: SessionDep, workspace_id: WorkspaceIdDep) -> list[TemplateRead]:
    workflows = WorkflowRepository(session)
    agents = AgentRepository(session)

    items: list[TemplateRead] = []
    for template in TEMPLATES:
        installed = await workflows.get_by_slug(workspace_id, template.slug)
        missing = [
            spec.slug
            for spec in template.agents
            if await agents.get_by_slug(workspace_id, spec.slug) is None
        ]
        items.append(
            TemplateRead(
                slug=template.slug,
                name=template.name,
                summary=template.summary,
                description=template.description,
                category=template.category,
                highlights=list(template.highlights),
                agent_slugs=[spec.slug for spec in template.agents],
                node_count=len(
                    template.build({spec.slug: "" for spec in template.agents})["nodes"]
                ),
                installed=installed is not None,
                published=installed is not None and installed.published_version_id is not None,
                workflow_id=installed.id if installed else None,
                agents_to_create=missing,
            )
        )
    return items


@router.post(
    "/workflow-templates/{template_slug}/install",
    response_model=TemplateInstallResult,
    status_code=status.HTTP_201_CREATED,
    summary="Install and publish a template",
    description=(
        "Creates any missing agents, writes the graph, and publishes it. An "
        "agent whose slug already exists is reused rather than overwritten, so "
        "re-installing never discards a persona someone has tuned."
    ),
)
async def install_template(
    template_slug: str, session: SessionDep, workspace_id: WorkspaceIdDep
) -> TemplateInstallResult:
    if template_slug not in TEMPLATES_BY_SLUG:
        raise NotFoundError(
            "Unknown workflow template.",
            details={"templateSlug": template_slug, "known": sorted(TEMPLATES_BY_SLUG)},
        )

    result = await TemplateInstaller(session, workspace_id=workspace_id).install(template_slug)
    await session.commit()

    return TemplateInstallResult(
        template_slug=result.template_slug,
        workflow_id=result.workflow_id,
        workflow_slug=result.workflow_slug,
        version=result.version,
        agents_created=list(result.agents_created),
        agents_reused=list(result.agents_reused),
    )


__all__ = ["router"]
