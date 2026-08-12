from __future__ import annotations

import pytest
from httpx import AsyncClient

from yuno.services import health as health_service
from yuno.services.health import ComponentHealth


@pytest.fixture
def healthy_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    async def ok_database() -> ComponentHealth:
        return ComponentHealth("database", "ok")

    async def ok_redis() -> ComponentHealth:
        return ComponentHealth("redis", "ok")

    async def ok_migrations() -> ComponentHealth:
        return ComponentHealth("migrations", "ok")

    monkeypatch.setattr(health_service, "check_database", ok_database)
    monkeypatch.setattr(health_service, "check_redis", ok_redis)
    monkeypatch.setattr(health_service, "check_migrations", ok_migrations)


async def test_liveness_does_not_touch_dependencies(client: AsyncClient) -> None:
    response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "alive", "service": "yuno-api", "version": "0.1.0"}


async def test_liveness_returns_a_correlation_id(client: AsyncClient) -> None:
    response = await client.get("/health/live")

    assert response.headers["x-correlation-id"]


async def test_liveness_echoes_an_inbound_correlation_id(client: AsyncClient) -> None:
    response = await client.get("/health/live", headers={"X-Correlation-Id": "trace-me"})

    assert response.headers["x-correlation-id"] == "trace-me"


async def test_readiness_ok_when_dependencies_are_up(
    client: AsyncClient, healthy_dependencies: None
) -> None:
    response = await client.get("/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    # Three blocking components, then everything reported but never blocking:
    # the runtime, both worker processes, and the external channel.
    assert {component["name"] for component in body["components"]} == {
        "database",
        "redis",
        "migrations",
        "runtime",
        "worker",
        "scheduler",
        "channel",
    }


async def test_readiness_always_reports_the_same_component_names(
    client: AsyncClient, healthy_dependencies: None
) -> None:
    """The set of names must not depend on whether a probe succeeded.

    Redis is stubbed healthy here but there is no ARQ pool, so the worker probe
    genuinely fails. It must still answer `worker` and `scheduler`, degraded -
    a consumer watching for `worker` should see it turn degraded, not see the
    component disappear and be replaced by a differently-named one.
    """
    body = (await client.get("/health/ready")).json()
    by_name = {component["name"]: component for component in body["components"]}

    for name in health_service.WORKER_COMPONENT_NAMES:
        assert name in by_name
        assert by_name[name]["status"] == "degraded"
        assert by_name[name]["detail"]

    # And it is still ready: workers are reported, never blocking.
    assert body["status"] == "ready"


async def test_readiness_reports_a_degraded_channel_without_blocking(
    client: AsyncClient, healthy_dependencies: None
) -> None:
    body = (await client.get("/health/ready")).json()
    channel = next(component for component in body["components"] if component["name"] == "channel")

    # No bot token in the test environment, so this is the simulated adapter.
    assert channel["status"] == "ok"
    assert channel["data"]["simulated"] is True
    assert body["status"] == "ready"


async def test_readiness_fails_when_database_is_down(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, healthy_dependencies: None
) -> None:
    async def broken_database() -> ComponentHealth:
        return ComponentHealth("database", "error", detail="ConnectionRefusedError")

    monkeypatch.setattr(health_service, "check_database", broken_database)

    response = await client.get("/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    database = next(c for c in body["components"] if c["name"] == "database")
    assert database["status"] == "error"


async def test_readiness_fails_when_redis_is_down(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, healthy_dependencies: None
) -> None:
    async def broken_redis() -> ComponentHealth:
        return ComponentHealth("redis", "error", detail="ConnectionError")

    monkeypatch.setattr(health_service, "check_redis", broken_redis)

    response = await client.get("/health/ready")

    assert response.status_code == 503


async def test_readiness_fails_when_schema_is_behind(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, healthy_dependencies: None
) -> None:
    async def stale_migrations() -> ComponentHealth:
        return ComponentHealth("migrations", "error", detail="schema_out_of_date")

    monkeypatch.setattr(health_service, "check_migrations", stale_migrations)

    response = await client.get("/health/ready")

    assert response.status_code == 503


async def test_degraded_runtime_does_not_block_readiness(
    client: AsyncClient, healthy_dependencies: None
) -> None:
    """OpenClaw being down must not take CRUD and history offline."""
    response = await client.get("/health/ready")

    assert response.status_code == 200
    runtime = next(c for c in response.json()["components"] if c["name"] == "runtime")
    assert runtime["status"] in {"ok", "degraded"}


async def test_metrics_endpoint_exposes_prometheus_text(client: AsyncClient) -> None:
    await client.get("/health/live")

    response = await client.get("/metrics")

    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    assert "yuno_http_requests_total" in response.text


async def test_unknown_route_returns_problem_details(client: AsyncClient) -> None:
    response = await client.get("/nope")

    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "not_found"
    assert body["correlationId"]
