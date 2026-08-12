"""Workspace bootstrap.

Local admin mode uses one workspace with a fixed id from `LOCAL_WORKSPACE_ID`.
Creating it is idempotent, so every process can attempt it at startup without
racing, and a fresh database becomes usable without a manual step.
"""

from __future__ import annotations

from yuno.core.config import Settings
from yuno.core.logging import get_logger
from yuno.db.repositories.workspace import WorkspaceRepository
from yuno.db.session import unit_of_work

logger = get_logger(__name__)


async def ensure_local_workspace(settings: Settings) -> bool:
    """Create the local workspace if it is missing.

    Returns False when the database was unreachable. Startup deliberately does
    not fail on that: readiness already reports the database as down, and CRUD
    should recover on its own once PostgreSQL returns.
    """
    try:
        async with unit_of_work() as session:
            await WorkspaceRepository(session).ensure_exists(
                settings.local_workspace_id, name="Local workspace"
            )
    except Exception as exc:  # noqa: BLE001 - startup must not crash on this
        logger.warning("bootstrap.workspace_unavailable", error=type(exc).__name__)
        return False

    logger.info("bootstrap.workspace_ready", workspace_id=str(settings.local_workspace_id))
    return True


__all__ = ["ensure_local_workspace"]
