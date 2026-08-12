"""Identifier helpers.

All persisted identifiers are UUIDv7 so that primary keys sort by creation time,
which keeps index locality good and makes event ordering debuggable.
"""

from __future__ import annotations

import uuid

from uuid6 import uuid7


def new_id() -> uuid.UUID:
    """Generate a time-ordered UUIDv7."""
    return uuid7()


def new_correlation_id() -> str:
    """Correlation identifiers are opaque strings in logs and headers."""
    return str(uuid7())


def parse_uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return None


__all__ = ["new_correlation_id", "new_id", "parse_uuid"]
