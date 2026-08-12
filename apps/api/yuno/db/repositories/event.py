"""Event log repository.

Events are append-only. They are inserted in the same transaction as the state
change they describe, and read back by `sequence` for SSE replay.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.db.models.event import Event

MAX_PAGE = 500


class EventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def append(
        self,
        *,
        workspace_id: uuid.UUID,
        type: str,
        payload: dict[str, Any],
        correlation_id: str,
        run_id: uuid.UUID | None = None,
        run_node_id: uuid.UUID | None = None,
        agent_id: uuid.UUID | None = None,
    ) -> Event:
        event = Event(
            workspace_id=workspace_id,
            run_id=run_id,
            run_node_id=run_node_id,
            agent_id=agent_id,
            type=type,
            payload_json=payload,
            correlation_id=correlation_id,
        )
        self._session.add(event)
        return event

    async def list_for_run(
        self,
        run_id: uuid.UUID,
        *,
        after_sequence: int = 0,
        limit: int = MAX_PAGE,
    ) -> Sequence[Event]:
        result = await self._session.execute(
            select(Event)
            .where(Event.run_id == run_id, Event.sequence > after_sequence)
            .order_by(Event.sequence)
            .limit(min(limit, MAX_PAGE))
        )
        return result.scalars().all()

    async def list_for_workspace(
        self,
        workspace_id: uuid.UUID,
        *,
        after_sequence: int = 0,
        limit: int = MAX_PAGE,
    ) -> Sequence[Event]:
        result = await self._session.execute(
            select(Event)
            .where(Event.workspace_id == workspace_id, Event.sequence > after_sequence)
            .order_by(Event.sequence)
            .limit(min(limit, MAX_PAGE))
        )
        return result.scalars().all()

    async def latest_sequence(
        self, workspace_id: uuid.UUID, *, run_id: uuid.UUID | None = None
    ) -> int:
        """The highest sequence written so far, or 0 when the log is empty.

        Used as the starting cursor for a consumer that wants to be told when
        something changes rather than to rebuild a timeline from the beginning.
        """
        statement = select(func.max(Event.sequence)).where(Event.workspace_id == workspace_id)
        if run_id is not None:
            statement = statement.where(Event.run_id == run_id)
        return int(await self._session.scalar(statement) or 0)


__all__ = ["MAX_PAGE", "EventRepository"]
