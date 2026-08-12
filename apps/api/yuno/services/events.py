"""Event append and post-commit notification.

Two rules hold everywhere:

1. An event is inserted in the same transaction as the state change it
   describes. If the transaction rolls back, the event never existed.
2. The Redis notification is published only *after* that transaction commits.
   Losing the notification costs latency, never correctness, because the SSE
   endpoint also polls PostgreSQL.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from yuno.core.logging import get_logger
from yuno.db.models.event import Event
from yuno.db.repositories.event import EventRepository
from yuno.observability.metrics import EVENTS_APPENDED

logger = get_logger(__name__)

EVENT_CHANNEL_PREFIX = "yuno:events"


def run_channel(run_id: uuid.UUID) -> str:
    return f"{EVENT_CHANNEL_PREFIX}:run:{run_id}"


def workspace_channel(workspace_id: uuid.UUID) -> str:
    return f"{EVENT_CHANNEL_PREFIX}:workspace:{workspace_id}"


@dataclass
class PendingNotifications:
    """Channels to wake after the current transaction commits."""

    run_ids: set[uuid.UUID] = field(default_factory=set)
    workspace_ids: set[uuid.UUID] = field(default_factory=set)

    def merge(self, other: PendingNotifications) -> None:
        self.run_ids |= other.run_ids
        self.workspace_ids |= other.workspace_ids

    @property
    def is_empty(self) -> bool:
        return not self.run_ids and not self.workspace_ids


class EventService:
    """Appends durable events and tracks which streams to wake."""

    def __init__(self, session: AsyncSession) -> None:
        self._events = EventRepository(session)
        self.pending = PendingNotifications()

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
        event = self._events.append(
            workspace_id=workspace_id,
            type=type,
            payload=payload,
            correlation_id=correlation_id,
            run_id=run_id,
            run_node_id=run_node_id,
            agent_id=agent_id,
        )
        EVENTS_APPENDED.labels(type).inc()
        self.pending.workspace_ids.add(workspace_id)
        if run_id is not None:
            self.pending.run_ids.add(run_id)
        return event


async def notify(pending: PendingNotifications) -> None:
    """Publish wake-ups. Call this only after the transaction has committed."""
    if pending.is_empty:
        return

    from yuno.core.redis import get_redis

    try:
        redis = get_redis()
        for run_id in pending.run_ids:
            await redis.publish(run_channel(run_id), "1")
        for workspace_id in pending.workspace_ids:
            await redis.publish(workspace_channel(workspace_id), "1")
    except Exception as exc:  # noqa: BLE001 - a lost wake-up is not a failure
        logger.warning("events.notify_failed", error=type(exc).__name__)


__all__ = [
    "EVENT_CHANNEL_PREFIX",
    "EventService",
    "PendingNotifications",
    "notify",
    "run_channel",
    "workspace_channel",
]
