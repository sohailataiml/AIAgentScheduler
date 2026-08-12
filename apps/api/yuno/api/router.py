"""Versioned API router assembly.

Health and metrics live at the root so probes are stable across API versions;
everything else is mounted under `/api/v1`.
"""

from __future__ import annotations

from fastapi import APIRouter

from yuno.api.routes import (
    agents,
    channels,
    events,
    governance,
    health,
    integrations,
    messaging,
    operations,
    runs,
    templates,
    workflows,
)

root_router = APIRouter()
root_router.include_router(health.router)
# Webhooks are registered with a third party, which keeps posting to whatever
# URL it was given. Versioning that path would break the integration on the day
# the API version changes.
root_router.include_router(integrations.router)

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(agents.router)
api_v1_router.include_router(workflows.router)
api_v1_router.include_router(templates.router)
api_v1_router.include_router(runs.router)
api_v1_router.include_router(events.router)
api_v1_router.include_router(messaging.router)
api_v1_router.include_router(governance.router)
api_v1_router.include_router(channels.router)
api_v1_router.include_router(operations.router)


def build_routers() -> tuple[APIRouter, APIRouter]:
    return root_router, api_v1_router


__all__ = ["api_v1_router", "build_routers", "root_router"]
