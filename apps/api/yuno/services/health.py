"""Liveness and readiness checks.

Readiness fails when PostgreSQL or Redis is unavailable, or when the database
schema is behind the migrations shipped with this build. The agent runtime is
reported separately and never fails readiness, so CRUD and historical inspection
stay available while OpenClaw is down.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import text

from yuno.core.config import Settings
from yuno.core.logging import get_logger
from yuno.core.redis import get_redis
from yuno.db.session import get_engine

logger = get_logger(__name__)

CheckStatus = Literal["ok", "error", "degraded"]

_ALEMBIC_DIR = Path(__file__).resolve().parents[2] / "alembic"
_CHECK_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class ComponentHealth:
    name: str
    status: CheckStatus
    detail: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def is_blocking_failure(self) -> bool:
        return self.status == "error"


@dataclass(frozen=True)
class ReadinessReport:
    status: Literal["ready", "not_ready"]
    components: list[ComponentHealth]

    def as_payload(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "components": [
                {
                    "name": component.name,
                    "status": component.status,
                    **({"detail": component.detail} if component.detail else {}),
                    **({"data": component.data} if component.data else {}),
                }
                for component in self.components
            ],
        }


@lru_cache(maxsize=1)
def expected_head_revisions() -> frozenset[str]:
    """Head revisions of the migration scripts bundled with this build.

    Cached: the scripts ship inside the image and cannot change while the
    process runs, and re-reading them on every readiness probe would reload
    Alembic's plugin registry each time.
    """
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", str(_ALEMBIC_DIR))
    script = ScriptDirectory.from_config(config)
    return frozenset(script.get_heads())


async def check_database() -> ComponentHealth:
    try:
        async with asyncio.timeout(_CHECK_TIMEOUT_SECONDS):
            engine = get_engine()
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - readiness must never raise
        logger.warning("health.database_unavailable", error=type(exc).__name__)
        return ComponentHealth("database", "error", detail=type(exc).__name__)
    return ComponentHealth("database", "ok")


async def check_redis() -> ComponentHealth:
    try:
        async with asyncio.timeout(_CHECK_TIMEOUT_SECONDS):
            await get_redis().ping()
    except Exception as exc:  # noqa: BLE001
        logger.warning("health.redis_unavailable", error=type(exc).__name__)
        return ComponentHealth("redis", "error", detail=type(exc).__name__)
    return ComponentHealth("redis", "ok")


async def check_migrations() -> ComponentHealth:
    """Compare `alembic_version` against the heads in this build."""
    try:
        expected = expected_head_revisions()
    except Exception as exc:  # noqa: BLE001
        return ComponentHealth("migrations", "error", detail=f"unreadable:{type(exc).__name__}")

    if not expected:
        return ComponentHealth("migrations", "ok", data={"expected": [], "applied": []})

    try:
        async with asyncio.timeout(_CHECK_TIMEOUT_SECONDS):
            engine = get_engine()
            async with engine.connect() as connection:
                result = await connection.execute(text("SELECT version_num FROM alembic_version"))
                applied = {row[0] for row in result}
    except Exception as exc:  # noqa: BLE001
        return ComponentHealth("migrations", "error", detail=type(exc).__name__)

    if applied != expected:
        return ComponentHealth(
            "migrations",
            "error",
            detail="schema_out_of_date",
            data={"expected": sorted(expected), "applied": sorted(applied)},
        )
    return ComponentHealth("migrations", "ok", data={"applied": sorted(applied)})


async def readiness(settings: Settings) -> ReadinessReport:
    database, redis_health = await asyncio.gather(check_database(), check_redis())

    components = [database, redis_health]
    # Only probe the schema once the database itself answered.
    components.append(
        await check_migrations()
        if database.status == "ok"
        else ComponentHealth("migrations", "error", detail="database_unavailable")
    )
    # Everything below is reported and never blocking. The control plane can
    # still serve configuration and history with a dead runtime, no workers, and
    # an unreachable bot - and saying "not ready" would take all of that away at
    # exactly the moment an operator needs to look at it.
    components.append(await _runtime_component(settings))
    components.extend(
        await _worker_components()
        if redis_health.status == "ok"
        else _workers_unknown("redis_unavailable")
    )
    components.append(await _channel_component(settings))

    blocking = any(component.is_blocking_failure for component in components[:3])
    return ReadinessReport("not_ready" if blocking else "ready", components)


WORKER_COMPONENT_NAMES: tuple[str, ...] = ("worker", "scheduler")
"""The component names readiness always reports.

Always the same set, whatever happened. A probe that failed reports these two as
degraded rather than collapsing into one differently-named component: a consumer
watching for `worker` should see it turn degraded, not see it disappear."""


async def _worker_components() -> list[ComponentHealth]:
    """Worker and scheduler liveness, from their ARQ heartbeat keys."""
    try:
        from yuno.services.operations import worker_liveness

        async with asyncio.timeout(_CHECK_TIMEOUT_SECONDS):
            liveness = await worker_liveness()
    except Exception as exc:  # noqa: BLE001 - readiness must never raise
        return _workers_unknown(type(exc).__name__)

    return [
        ComponentHealth(
            worker.name,
            "ok" if worker.alive else "degraded",
            detail=None if worker.alive else worker.detail,
        )
        for worker in liveness
    ]


def _workers_unknown(reason: str) -> list[ComponentHealth]:
    return [ComponentHealth(name, "degraded", detail=reason) for name in WORKER_COMPONENT_NAMES]


async def _channel_component(settings: Settings) -> ComponentHealth:
    """External channel health. Reported, never blocking."""
    try:
        from yuno.channels.registry import get_channel_adapter

        async with asyncio.timeout(_CHECK_TIMEOUT_SECONDS):
            adapter = get_channel_adapter(settings)
            health = await adapter.health()
    except Exception as exc:  # noqa: BLE001
        return ComponentHealth("channel", "degraded", detail=type(exc).__name__)

    return ComponentHealth(
        "channel",
        "ok" if health.healthy else "degraded",
        detail=health.detail,
        data={"kind": health.channel, **health.data},
    )


async def _runtime_component(settings: Settings) -> ComponentHealth:
    """Agent runtime health, reported but never blocking."""
    try:
        from yuno.runtimes.registry import get_runtime
    except ImportError:  # pragma: no cover - runtime package always ships
        return ComponentHealth("runtime", "degraded", detail="runtime_registry_missing")

    try:
        async with asyncio.timeout(_CHECK_TIMEOUT_SECONDS):
            health = await get_runtime(settings).health()
    except Exception as exc:  # noqa: BLE001
        return ComponentHealth(
            "runtime",
            "degraded",
            detail=type(exc).__name__,
            data={"kind": settings.agent_runtime},
        )

    return ComponentHealth(
        "runtime",
        "ok" if health.healthy else "degraded",
        detail=health.detail,
        data={"kind": health.kind, "version": health.version},
    )


__all__ = [
    "WORKER_COMPONENT_NAMES",
    "ComponentHealth",
    "ReadinessReport",
    "check_database",
    "check_migrations",
    "check_redis",
    "expected_head_revisions",
    "readiness",
]
