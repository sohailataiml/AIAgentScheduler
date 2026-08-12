"""Idempotency key repository.

The unique constraint on `(workspace_id, scope, key)` is the enforcement point:
a concurrent duplicate loses the insert race and is then read back, so two
identical requests can never both perform the command.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.db.models.idempotency import IdempotencyKey
from yuno.db.util import rows_affected

DEFAULT_TTL = timedelta(hours=24)


def hash_request(payload: Any) -> str:
    """Stable hash of a request body, independent of key order."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class IdempotencyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, workspace_id: uuid.UUID, scope: str, key: str) -> IdempotencyKey | None:
        result = await self._session.execute(
            select(IdempotencyKey).where(
                IdempotencyKey.workspace_id == workspace_id,
                IdempotencyKey.scope == scope,
                IdempotencyKey.key == key,
            )
        )
        return result.scalar_one_or_none()

    async def claim(
        self,
        *,
        workspace_id: uuid.UUID,
        scope: str,
        key: str,
        request_hash: str,
        response: dict[str, Any],
        status_code: int,
        ttl: timedelta = DEFAULT_TTL,
    ) -> bool:
        """Record the outcome of a command. False means the key already existed."""
        statement = (
            insert(IdempotencyKey)
            .values(
                workspace_id=workspace_id,
                scope=scope,
                key=key,
                request_hash=request_hash,
                response_json=response,
                status_code=status_code,
                expires_at=datetime.now(UTC) + ttl,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    IdempotencyKey.workspace_id,
                    IdempotencyKey.scope,
                    IdempotencyKey.key,
                ]
            )
        )
        result = await self._session.execute(statement)
        return bool(rows_affected(result))

    async def purge_expired(self, *, now: datetime | None = None) -> int:
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            delete(IdempotencyKey).where(IdempotencyKey.expires_at <= moment)
        )
        return rows_affected(result)


__all__ = ["DEFAULT_TTL", "IdempotencyRepository", "hash_request"]
