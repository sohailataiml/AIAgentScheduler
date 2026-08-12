"""Shared test fixtures.

Unit tests never touch PostgreSQL or Redis. Integration tests are marked with
`@pytest.mark.integration` and require `TEST_DATABASE_URL` / `TEST_REDIS_URL`;
CI always sets both, so those tests are never silently skipped there.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from yuno.core.config import Settings, reset_settings_cache


@pytest.fixture(autouse=True)
def _test_logging() -> None:
    """Send structlog nowhere, re-bound before every test.

    Per test rather than per session because application code calls
    `configure_logging()` during app and worker startup, which would otherwise
    replace this binding for everything that ran afterwards.

    structlog's default `PrintLogger` captures a `stdout` handle when it is
    first materialised. pytest replaces and later closes that handle between
    modules, so any log call afterwards dies with "I/O operation on closed
    file" - a failure in whichever test happened to log, having nothing to do
    with that test. Binding a dropping logger removes the landmine entirely;
    log *content* is still asserted by `tests/unit/test_logging.py`, which
    configures logging explicitly inside the test that needs it.
    """
    import structlog

    structlog.configure(
        processors=[],
        logger_factory=structlog.ReturnLoggerFactory(),
        cache_logger_on_first_use=False,
    )


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep every test independent of the developer's local `.env`.

    Every setting a test asserts on has to be pinned here, not just the ones
    that looked important when it was written. A developer who sets
    `TELEGRAM_WEBHOOK_SECRET` locally to try the webhook should not thereby
    fail a test about what happens when it is unset - and the failure, when it
    comes, points at the assertion rather than at the `.env` that caused it.
    """
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://yuno:yuno@localhost:5432/yuno_test")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/15")
    monkeypatch.setenv("AGENT_RUNTIME", "fake")
    monkeypatch.setenv("OPENCLAW_TRANSPORT", "http")
    monkeypatch.setenv("OPENCLAW_BASE_URL", "http://openclaw.invalid:18789")
    monkeypatch.setenv("OPENCLAW_GATEWAY_TOKEN", "")
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_PATH_SECRET", "")
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "")
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", "http://telegram.invalid")
    monkeypatch.setenv("API_PUBLIC_URL", "http://localhost:8000")
    reset_settings_cache()
    # The channel adapter is cached per process and holds a connection pool, so
    # a test that changed the token must not inherit the previous adapter.
    from yuno.channels.registry import reset_channel_adapters

    reset_channel_adapters()
    yield
    reset_settings_cache()
    reset_channel_adapters()


@pytest.fixture
def settings() -> Settings:
    return Settings()


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    from yuno.main import create_app

    return create_app(settings)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


# --- Integration support --------------------------------------------------


def integration_database_url() -> str | None:
    return os.environ.get("TEST_DATABASE_URL")


def integration_redis_url() -> str | None:
    return os.environ.get("TEST_REDIS_URL")


requires_postgres = pytest.mark.skipif(
    integration_database_url() is None,
    reason="TEST_DATABASE_URL is not set",
)

requires_redis = pytest.mark.skipif(
    integration_redis_url() is None,
    reason="TEST_REDIS_URL is not set",
)
