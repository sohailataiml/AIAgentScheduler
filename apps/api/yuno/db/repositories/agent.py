"""Agent repository."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.db.models.agent import Agent
from yuno.domain.enums import AgentStatus


class AgentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> Agent | None:
        result = await self._session.execute(
            select(Agent).where(Agent.id == agent_id, Agent.workspace_id == workspace_id)
        )
        return result.scalar_one_or_none()

    async def get_by_slug(self, workspace_id: uuid.UUID, slug: str) -> Agent | None:
        result = await self._session.execute(
            select(Agent).where(Agent.slug == slug, Agent.workspace_id == workspace_id)
        )
        return result.scalar_one_or_none()

    async def list(
        self,
        workspace_id: uuid.UUID,
        *,
        status: AgentStatus | None = None,
        include_archived: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[Agent], int]:
        """Return one page of agents plus the total matching count."""
        base = self._filtered(workspace_id, status=status, include_archived=include_archived)

        total_result = await self._session.execute(
            select(func.count()).select_from(base.subquery())
        )
        total = int(total_result.scalar_one())

        page = await self._session.execute(
            base.order_by(Agent.created_at.desc(), Agent.id.desc()).limit(limit).offset(offset)
        )
        return page.scalars().all(), total

    def _filtered(
        self,
        workspace_id: uuid.UUID,
        *,
        status: AgentStatus | None,
        include_archived: bool,
    ) -> Select[tuple[Agent]]:
        statement = select(Agent).where(Agent.workspace_id == workspace_id)
        if status is not None:
            return statement.where(Agent.status == status.value)
        if not include_archived:
            statement = statement.where(Agent.status != AgentStatus.ARCHIVED.value)
        return statement

    def add(self, agent: Agent) -> Agent:
        self._session.add(agent)
        return agent


__all__ = ["AgentRepository"]
