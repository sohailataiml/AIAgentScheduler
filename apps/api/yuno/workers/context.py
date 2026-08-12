"""Shared ARQ worker lifecycle.

Workers call the same application services as HTTP routes. The only difference
is where the command comes from, so startup here mirrors API startup: configure
logging, then let the lazy engine/pool helpers do the rest.
"""

from __future__ import annotations

from typing import Any

from yuno.core.config import Settings, get_settings
from yuno.core.logging import configure_logging, get_logger
from yuno.core.redis import close_redis
from yuno.db.session import dispose_engine

logger = get_logger("yuno.worker")

type JobContext = dict[Any, Any]
"""The mutable dict ARQ threads through startup, every job, and shutdown.

Typed as `dict[Any, Any]` to match `arq.typing.WorkerCoroutine`; read values
through the helpers below rather than indexing it directly.
"""


async def on_startup(ctx: JobContext, *, service_name: str = "yuno-worker") -> None:
    settings = get_settings()
    configure_logging(settings, service_name=service_name)
    ctx["settings"] = settings

    # Idempotent, and tolerant of a database that is still coming up.
    from yuno.services.bootstrap import ensure_local_workspace

    await ensure_local_workspace(settings)

    logger.info(
        "worker.startup",
        service=service_name,
        agent_runtime=settings.agent_runtime,
    )


async def on_shutdown(ctx: JobContext) -> None:
    del ctx
    await close_redis()
    await dispose_engine()
    logger.info("worker.shutdown")


def settings_from(ctx: JobContext) -> Settings:
    resolved = ctx.get("settings")
    if isinstance(resolved, Settings):
        return resolved
    return get_settings()


__all__ = ["JobContext", "on_shutdown", "on_startup", "settings_from"]
