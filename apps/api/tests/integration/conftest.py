"""Integration test harness.

These tests run against a real PostgreSQL and a real Redis, because the
behaviours they cover - conditional updates, unique constraints, lease
expiry, pub/sub wake-ups - do not exist in a mock. CI always provides both, so
they never silently skip there.

The schema is built by running the real Alembic migrations, which makes
"migrations apply to an empty database" part of every integration run.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from yuno.core.config import Settings, get_settings, reset_settings_cache
from yuno.core.redis import close_redis, set_arq_pool
from yuno.db.repositories.workspace import WorkspaceRepository
from yuno.db.session import set_session_factory

pytestmark = pytest.mark.integration

API_DIR = Path(__file__).resolve().parents[2]

TABLES_IN_TRUNCATION_ORDER = (
    "events",
    "dead_letters",
    "outbox_messages",
    "agent_messages",
    "guardrail_decisions",
    "channel_updates",
    "channel_outputs",
    "channel_connections",
    "run_edges",
    "run_loop_counters",
    "run_nodes",
    "workflow_runs",
    "workflow_versions",
    "workflows",
    "conversation_summaries",
    "memories",
    "schedule_occurrences",
    "agent_schedules",
    "idempotency_keys",
    "agents",
    "workspaces",
)

WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-0000000000ff")


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"{name} is not set")
    return value


@pytest.fixture(scope="session")
def database_url() -> str:
    return _require("TEST_DATABASE_URL")


@pytest.fixture(scope="session")
def redis_url() -> str:
    return _require("TEST_REDIS_URL")


@pytest.fixture(autouse=True)
def integration_settings(
    monkeypatch: pytest.MonkeyPatch, database_url: str, redis_url: str
) -> Iterator[Settings]:
    """Point the process at the test infrastructure.

    Declared in this conftest so it runs after the root `_isolated_settings`
    fixture and therefore wins.
    """
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("REDIS_URL", redis_url)
    monkeypatch.setenv("AGENT_RUNTIME", "fake")
    monkeypatch.setenv("LOCAL_WORKSPACE_ID", str(WORKSPACE_ID))
    monkeypatch.setenv("NODE_LEASE_SECONDS", "30")
    reset_settings_cache()
    yield get_settings()
    reset_settings_cache()


@pytest.fixture(scope="session", autouse=True)
def migrated_database(database_url: str) -> Iterator[None]:
    """Build the schema once per session using the real migrations."""
    from alembic.config import Config

    from alembic import command

    config = Config(str(API_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(API_DIR / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url)

    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = database_url
    reset_settings_cache()
    try:
        command.upgrade(config, "head")
        yield
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous
        reset_settings_cache()


@pytest.fixture
async def session_factory(
    database_url: str, integration_settings: Settings, migrated_database: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A fresh engine per test, with every table truncated first."""
    engine = create_async_engine(database_url, poolclass=None)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    set_session_factory(factory)

    async with engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE TABLE "
                + ", ".join(TABLES_IN_TRUNCATION_ORDER)
                + " RESTART IDENTITY CASCADE"
            )
        )

    async with factory() as session:
        await WorkspaceRepository(session).ensure_exists(WORKSPACE_ID, name="Test workspace")
        await session.commit()

    try:
        yield factory
    finally:
        set_session_factory(None)
        set_arq_pool(None)
        await close_redis()
        await engine.dispose()


@pytest.fixture
async def session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with session_factory() as active:
        yield active


@pytest.fixture
async def api_client(
    session_factory: async_sessionmaker[AsyncSession], integration_settings: Settings
) -> AsyncIterator[AsyncClient]:
    """An HTTP client bound to the real app and the test database."""
    from yuno.main import create_app

    app = create_app(integration_settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


@pytest.fixture
def agent_payload() -> dict[str, object]:
    return {
        "slug": "researcher",
        "name": "Researcher",
        "description": "Finds concise, sourced facts.",
        "persona": {"personaPrompt": "You are concise and factual.", "temperature": 0.2},
        "tools": {"allowed": ["memory_search"]},
        "memory": {"enabled": True, "maxItems": 5, "maxChars": 2000},
        "guardrails": {"maxOutputChars": 5000},
        "runtime": {"timeoutSeconds": 30, "maxAttempts": 3},
    }
