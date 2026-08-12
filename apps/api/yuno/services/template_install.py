"""Installing a workflow template.

Installing means: create whatever agents are missing, write the graph, publish
it. All three go through the ordinary services, so a template cannot produce an
agent or a workflow the console could not have produced itself.

It is idempotent in the way an operator expects. An agent whose slug already
exists is reused rather than duplicated or overwritten - somebody may have tuned
that persona, and a template install is not a licence to discard their work. The
workflow's draft is rewritten and republished, because that is the part being
asked for.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from yuno.api.schemas.agent import AgentCreate
from yuno.api.schemas.workflow import WorkflowCreate, WorkflowUpdate
from yuno.core.errors import ConflictError, NotFoundError
from yuno.core.logging import get_logger
from yuno.db.repositories.agent import AgentRepository
from yuno.db.repositories.workflow import WorkflowRepository
from yuno.domain.templates import TEMPLATES_BY_SLUG, WorkflowTemplate
from yuno.services.agents import AgentService
from yuno.services.workflows import WorkflowService

logger = get_logger("yuno.templates")


@dataclass(frozen=True, slots=True)
class InstallResult:
    """What an install actually did, so the console can say so precisely."""

    template_slug: str
    workflow_id: uuid.UUID
    workflow_slug: str
    version: int
    agents_created: tuple[str, ...] = field(default_factory=tuple)
    agents_reused: tuple[str, ...] = field(default_factory=tuple)


class TemplateInstaller:
    """Installs one template inside the caller's transaction."""

    def __init__(self, session: AsyncSession, *, workspace_id: uuid.UUID) -> None:
        self._session = session
        self._workspace_id = workspace_id
        self._agents = AgentRepository(session)
        self._workflows = WorkflowRepository(session)

    async def install(self, template_slug: str) -> InstallResult:
        template = TEMPLATES_BY_SLUG.get(template_slug)
        if template is None:
            raise NotFoundError(
                "Unknown workflow template.",
                details={"templateSlug": template_slug, "known": sorted(TEMPLATES_BY_SLUG)},
            )

        agent_ids, created, reused = await self._ensure_agents(template)
        workflow_id, slug, version = await self._publish_workflow(template, agent_ids)

        logger.info(
            "template.installed",
            template=template_slug,
            workflow=slug,
            version=version,
            created=len(created),
            reused=len(reused),
        )
        return InstallResult(
            template_slug=template_slug,
            workflow_id=workflow_id,
            workflow_slug=slug,
            version=version,
            agents_created=tuple(created),
            agents_reused=tuple(reused),
        )

    async def _ensure_agents(
        self, template: WorkflowTemplate
    ) -> tuple[dict[str, str], list[str], list[str]]:
        service = AgentService(self._session, workspace_id=self._workspace_id)
        ids: dict[str, str] = {}
        created: list[str] = []
        reused: list[str] = []

        for spec in template.agents:
            existing = await self._agents.get_by_slug(self._workspace_id, spec.slug)
            if existing is not None:
                # Someone may have edited this persona since the last install.
                # Reusing it is the only answer that does not throw that away.
                ids[spec.slug] = str(existing.id)
                reused.append(spec.slug)
                continue

            try:
                agent = await service.create(AgentCreate.model_validate(spec.payload))
            except ConflictError:  # pragma: no cover - concurrent install
                again = await self._agents.get_by_slug(self._workspace_id, spec.slug)
                if again is None:
                    raise
                ids[spec.slug] = str(again.id)
                reused.append(spec.slug)
                continue

            ids[spec.slug] = str(agent.id)
            created.append(spec.slug)

        return ids, created, reused

    async def _publish_workflow(
        self, template: WorkflowTemplate, agent_ids: dict[str, str]
    ) -> tuple[uuid.UUID, str, int]:
        definition = template.build(agent_ids)
        service = WorkflowService(self._session, workspace_id=self._workspace_id)
        existing = await self._workflows.get_by_slug(self._workspace_id, template.slug)

        if existing is None:
            workflow = await service.create(
                WorkflowCreate.model_validate(
                    {
                        "slug": template.slug,
                        "name": template.name,
                        "description": template.description,
                        "definition": definition,
                    }
                )
            )
        else:
            # Rewriting the draft is the point of a re-install: the agent ids
            # may have changed, and a stale graph pointing at a deleted agent
            # would fail validation at publish time anyway.
            workflow = await service.update(
                existing.id, WorkflowUpdate.model_validate({"definition": definition})
            )

        _, version = await service.publish(workflow.id, created_by=f"template:{template.slug}")
        return workflow.id, workflow.slug, version.version


__all__ = ["InstallResult", "TemplateInstaller"]
