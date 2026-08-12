"""Async engine, session factory, and unit-of-work helper.

A single engine per process is created lazily so that importing the module (for
example during Alembic autogenerate or unit tests) never opens a connection.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from yuno.core.config import Settings, get_settings

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def create_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        future=True,
    )


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_engine(get_settings())
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            expire_on_commit=False,
            autoflush=False,
        )
    return _session_factory


def set_session_factory(factory: async_sessionmaker[AsyncSession] | None) -> None:
    """Override the process session factory (used by integration tests)."""
    global _session_factory
    _session_factory = factory


async def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


@asynccontextmanager
async def unit_of_work() -> AsyncIterator[AsyncSession]:
    """Run a block inside one transaction.

    Every state transition plus the event that describes it must share a single
    unit of work. Never perform a network call or runtime invocation inside one.
    """
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise
        else:
            await session.commit()


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding a session; the caller controls commits."""
    factory = get_session_factory()
    async with factory() as session:
        yield session


__all__ = [
    "create_engine",
    "dispose_engine",
    "get_db_session",
    "get_engine",
    "get_session_factory",
    "set_session_factory",
    "unit_of_work",
]
