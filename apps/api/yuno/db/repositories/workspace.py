"""Workspace repository."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.db.models.workspace import Workspace

LOCAL_WORKSPACE_SLUG = "local"


class WorkspaceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, workspace_id: uuid.UUID) -> Workspace | None:
        return await self._session.get(Workspace, workspace_id)

    async def ensure_exists(
        self, workspace_id: uuid.UUID, *, name: str = "Local", slug: str = LOCAL_WORKSPACE_SLUG
    ) -> Workspace:
        """Idempotently create the workspace with a fixed id.

        Two processes starting at once must not race: `ON CONFLICT DO NOTHING`
        makes the insert safe, and the follow-up select returns whichever row won.
        """
        statement = (
            insert(Workspace)
            .values(id=workspace_id, name=name, slug=slug)
            .on_conflict_do_nothing(index_elements=[Workspace.id])
        )
        await self._session.execute(statement)

        result = await self._session.execute(select(Workspace).where(Workspace.id == workspace_id))
        workspace = result.scalar_one_or_none()
        if workspace is None:  # pragma: no cover - only if the row was deleted concurrently
            raise RuntimeError("workspace disappeared immediately after creation")
        return workspace


__all__ = ["LOCAL_WORKSPACE_SLUG", "WorkspaceRepository"]
