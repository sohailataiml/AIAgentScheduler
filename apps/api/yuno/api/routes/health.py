"""Health and metrics endpoints."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field

from yuno import __version__
from yuno.api.deps import SettingsDep
from yuno.observability.metrics import render_metrics
from yuno.services import health as health_service

router = APIRouter(tags=["health"])


class LivenessResponse(BaseModel):
    status: Literal["alive"] = "alive"
    service: str
    version: str


class ComponentStatus(BaseModel):
    name: str
    status: Literal["ok", "error", "degraded"]
    detail: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    components: list[ComponentStatus]


@router.get(
    "/health/live",
    response_model=LivenessResponse,
    summary="Liveness probe",
    description="Succeeds while the process is running. Never touches dependencies.",
)
async def live(settings: SettingsDep) -> LivenessResponse:
    return LivenessResponse(service=settings.service_name, version=__version__)


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    summary="Readiness probe",
    description=(
        "Checks PostgreSQL, Redis, and migration state. The agent runtime is "
        "reported separately and does not block readiness."
    ),
    responses={503: {"model": ReadinessResponse, "description": "A dependency is unavailable."}},
)
async def ready(settings: SettingsDep, response: Response) -> ReadinessResponse:
    report = await health_service.readiness(settings)
    if report.status == "not_ready":
        response.status_code = 503
    return ReadinessResponse.model_validate(report.as_payload())


@router.get(
    "/metrics",
    include_in_schema=False,
    summary="Prometheus exposition",
)
async def metrics() -> Response:
    payload, content_type = render_metrics()
    return Response(content=payload, media_type=content_type)


__all__ = ["router"]
