"""Shared FastAPI dependencies."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.core.config import Settings, get_settings
from yuno.db.session import get_db_session


def settings_dependency() -> Settings:
    return get_settings()


def correlation_id(request: Request) -> str:
    value = getattr(request.state, "correlation_id", None)
    return str(value) if value else ""


def workspace_id(settings: Annotated[Settings, Depends(settings_dependency)]) -> uuid.UUID:
    """The caller's workspace.

    Local admin mode resolves to the single seeded workspace. Every query is
    already scoped by this value, so adding real authentication later means
    replacing this one function - not rewriting the data access layer.
    """
    return settings.local_workspace_id


SettingsDep = Annotated[Settings, Depends(settings_dependency)]
SessionDep = Annotated[AsyncSession, Depends(get_db_session)]
CorrelationIdDep = Annotated[str, Depends(correlation_id)]
WorkspaceIdDep = Annotated[uuid.UUID, Depends(workspace_id)]

__all__ = [
    "CorrelationIdDep",
    "SessionDep",
    "SettingsDep",
    "WorkspaceIdDep",
    "correlation_id",
    "settings_dependency",
    "workspace_id",
]
