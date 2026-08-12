"""Declarative base and shared column conventions."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import BigInteger, DateTime, Integer, MetaData, func, text
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from yuno.core.ids import new_id

JSONB = pg.JSONB
PgUuid = pg.UUID

# Explicit constraint naming makes Alembic autogenerate deterministic and lets
# migrations drop constraints by name on any database.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)

    # Fetch server-generated values (created_at, updated_at) with RETURNING as
    # part of the INSERT/UPDATE. Without this the ORM expires those attributes
    # and refreshes them lazily on next access - which, under asyncio, raises
    # MissingGreenlet the moment a handler reads `updated_at` after committing.
    # SQLAlchemy declares this attribute itself, so it cannot be re-annotated.
    __mapper_args__ = {"eager_defaults": True}  # noqa: RUF012

    type_annotation_map: ClassVar[dict[Any, Any]] = {
        dict[str, Any]: JSONB,
        list[Any]: JSONB,
    }


def uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(PgUuid(as_uuid=True), primary_key=True, default=new_id)


def uuid_column(**kwargs: Any) -> Mapped[uuid.UUID]:
    return mapped_column(PgUuid(as_uuid=True), **kwargs)


class TimestampMixin:
    """`created_at` / `updated_at` maintained by the database clock."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class VersionMixin:
    """Optimistic concurrency token for records edited from the UI."""

    version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1"), default=1
    )


__all__ = [
    "JSONB",
    "NAMING_CONVENTION",
    "Base",
    "BigInteger",
    "PgUuid",
    "TimestampMixin",
    "VersionMixin",
    "uuid_column",
    "uuid_pk",
]
