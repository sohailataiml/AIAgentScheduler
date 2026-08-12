"""FastAPI application factory.

The control plane validates and persists commands, then returns. It never waits
for an agent turn: slow work is handed to ARQ workers over Redis.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from yuno import __version__
from yuno.api.errors import register_exception_handlers
from yuno.api.middleware import AccessLogMiddleware, CorrelationMiddleware
from yuno.api.router import build_routers
from yuno.core.config import Settings, get_settings
from yuno.core.logging import configure_logging, get_logger
from yuno.core.redis import close_redis
from yuno.db.session import dispose_engine
from yuno.services.bootstrap import ensure_local_workspace

logger = get_logger(__name__)

_QUIET_PATHS = frozenset({"/metrics", "/health/live"})

DESCRIPTION = """
Yuno orchestrates persistent AI agents: configuration, workflows, durable runs,
agent-to-agent messages, memory, schedules, guardrails, and delivery.

Agent execution itself is delegated to a pluggable runtime behind the
`AgentRuntime` port (`fake` for deterministic local/CI use, `openclaw` in
production).
""".strip()


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or get_settings()
    configure_logging(resolved)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "api.startup",
            version=__version__,
            environment=resolved.environment,
            agent_runtime=resolved.agent_runtime,
        )
        await ensure_local_workspace(resolved)
        try:
            yield
        finally:
            await close_redis()
            await dispose_engine()
            logger.info("api.shutdown")

    app = FastAPI(
        title="Yuno API",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
        openapi_url="/openapi.json",
        docs_url="/docs",
        redoc_url=None,
    )

    # Middleware runs bottom-up, so correlation binding wraps the access log.
    app.add_middleware(AccessLogMiddleware, excluded_paths=_QUIET_PATHS)
    app.add_middleware(CorrelationMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["X-Correlation-Id"],
    )

    register_exception_handlers(app)

    root_router, api_v1_router = build_routers()
    app.include_router(root_router)
    app.include_router(api_v1_router)

    return app


app = create_app()

__all__ = ["app", "create_app"]
