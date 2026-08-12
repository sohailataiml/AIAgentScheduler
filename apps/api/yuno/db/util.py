"""Small database helpers."""

from __future__ import annotations

from typing import Any, cast

from sqlalchemy import CursorResult
from sqlalchemy.engine import Result


def rows_affected(result: Result[Any]) -> int:
    """Row count of an INSERT/UPDATE/DELETE.

    `Session.execute` is typed as returning `Result`, but a DML statement always
    produces a `CursorResult`, which is where `rowcount` lives. Every
    conditional state transition in this codebase depends on that number.
    """
    return cast("CursorResult[Any]", result).rowcount


__all__ = ["rows_affected"]
