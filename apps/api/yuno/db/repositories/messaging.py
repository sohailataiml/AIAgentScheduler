"""Durable messaging repository.

Every state change here is a conditional UPDATE naming the expected status and,
where a lease is held, the expected lease owner. A second delivery worker with a
redelivered job matches zero rows and treats it as a no-op, which is what makes
at-least-once queue delivery safe on top of exactly-once effects.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.db.models.messaging import AgentMessage, DeadLetter, OutboxMessage
from yuno.db.util import rows_affected
from yuno.domain.enums import MessageStatus, OutboxStatus


class MessagingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # --- messages ---------------------------------------------------------

    async def insert_message(self, message: AgentMessage) -> AgentMessage | None:
        """Insert a message, or return None when its dedupe key already exists.

        `ON CONFLICT DO NOTHING` is the concurrency control: two workers
        replaying the same node execution both compute the same dedupe key, and
        only one message survives. The loser gets None and enqueues nothing.
        """
        values = {
            column.name: getattr(message, column.name)
            for column in AgentMessage.__table__.columns
            if getattr(message, column.name, None) is not None
        }
        result = await self._session.execute(
            pg_insert(AgentMessage)
            .values(**values)
            .on_conflict_do_nothing(constraint="uq_agent_messages_dedupe_key")
            .returning(AgentMessage)
        )
        stored: AgentMessage | None = result.scalar_one_or_none()
        return stored

    async def find_by_dedupe_key(
        self, workspace_id: uuid.UUID, dedupe_key: str
    ) -> AgentMessage | None:
        found: AgentMessage | None = await self._session.scalar(
            select(AgentMessage).where(
                AgentMessage.workspace_id == workspace_id,
                AgentMessage.dedupe_key == dedupe_key,
            )
        )
        return found

    async def get_message(
        self, workspace_id: uuid.UUID, message_id: uuid.UUID
    ) -> AgentMessage | None:
        found: AgentMessage | None = await self._session.scalar(
            select(AgentMessage).where(
                AgentMessage.id == message_id, AgentMessage.workspace_id == workspace_id
            )
        )
        return found

    async def list_messages(
        self,
        workspace_id: uuid.UUID,
        *,
        to_agent_id: uuid.UUID | None = None,
        from_agent_id: uuid.UUID | None = None,
        run_id: uuid.UUID | None = None,
        status: MessageStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[AgentMessage], int]:
        base: Select[tuple[AgentMessage]] = select(AgentMessage).where(
            AgentMessage.workspace_id == workspace_id
        )
        if to_agent_id is not None:
            base = base.where(AgentMessage.to_agent_id == to_agent_id)
        if from_agent_id is not None:
            base = base.where(AgentMessage.from_agent_id == from_agent_id)
        if run_id is not None:
            base = base.where(AgentMessage.workflow_run_id == run_id)
        if status is not None:
            base = base.where(AgentMessage.status == status.value)

        total = await self._session.scalar(select(func.count()).select_from(base.subquery()))
        page = await self._session.scalars(
            base.order_by(AgentMessage.created_at.desc(), AgentMessage.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return page.all(), int(total or 0)

    async def mark_message_delivered(
        self,
        message_id: uuid.UUID,
        *,
        delivered_run_id: uuid.UUID | None,
        now: datetime | None = None,
    ) -> bool:
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            update(AgentMessage)
            .where(
                AgentMessage.id == message_id,
                AgentMessage.status == MessageStatus.PENDING.value,
            )
            .values(
                status=MessageStatus.DELIVERED.value,
                delivered_at=moment,
                delivered_run_id=delivered_run_id,
                updated_at=moment,
            )
        )
        return bool(rows_affected(result))

    async def record_message_attempt(
        self, message_id: uuid.UUID, *, error: str | None, now: datetime | None = None
    ) -> None:
        """Keep the attempt counter and last error visible on the message.

        Duplicated from the outbox on purpose: an operator reading the inbox
        should see that a message is struggling without joining another table.
        """
        moment = now or datetime.now(UTC)
        await self._session.execute(
            update(AgentMessage)
            .where(AgentMessage.id == message_id)
            .values(
                delivery_attempts=AgentMessage.delivery_attempts + 1,
                last_error=error,
                updated_at=moment,
            )
        )

    async def mark_message_dead(
        self, message_id: uuid.UUID, *, now: datetime | None = None
    ) -> bool:
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            update(AgentMessage)
            .where(
                AgentMessage.id == message_id,
                AgentMessage.status == MessageStatus.PENDING.value,
            )
            .values(status=MessageStatus.DEAD_LETTER.value, updated_at=moment)
        )
        return bool(rows_affected(result))

    # --- outbox -----------------------------------------------------------

    async def insert_outbox(self, entry: OutboxMessage) -> OutboxMessage | None:
        values = {
            column.name: getattr(entry, column.name)
            for column in OutboxMessage.__table__.columns
            if getattr(entry, column.name, None) is not None
        }
        result = await self._session.execute(
            pg_insert(OutboxMessage)
            .values(**values)
            .on_conflict_do_nothing(constraint="uq_outbox_messages_message_id")
            .returning(OutboxMessage)
        )
        stored: OutboxMessage | None = result.scalar_one_or_none()
        return stored

    async def get_outbox_for_message(self, message_id: uuid.UUID) -> OutboxMessage | None:
        found: OutboxMessage | None = await self._session.scalar(
            select(OutboxMessage).where(OutboxMessage.message_id == message_id)
        )
        return found

    async def claim_outbox(
        self,
        outbox_id: uuid.UUID,
        *,
        lease_owner: uuid.UUID,
        lease_seconds: int,
        now: datetime | None = None,
    ) -> OutboxMessage | None:
        """Take ownership of one delivery attempt.

        Returns None when the entry is terminal, already leased by a live
        worker, or still backing off - each of which makes a redelivered job a
        safe no-op.
        """
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            update(OutboxMessage)
            .where(
                OutboxMessage.id == outbox_id,
                OutboxMessage.status.in_(
                    [OutboxStatus.PENDING.value, OutboxStatus.RETRY_WAIT.value]
                ),
                OutboxMessage.available_at <= moment,
            )
            .values(
                status=OutboxStatus.LEASED.value,
                lease_owner=lease_owner,
                lease_expires_at=moment + timedelta(seconds=lease_seconds),
                attempt=OutboxMessage.attempt + 1,
                updated_at=moment,
            )
            .returning(OutboxMessage)
        )
        return result.scalar_one_or_none()

    async def settle_outbox(
        self,
        outbox_id: uuid.UUID,
        *,
        lease_owner: uuid.UUID,
        status: OutboxStatus,
        available_at: datetime | None = None,
        error: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Finish one attempt. False means the lease was lost mid-delivery."""
        moment = now or datetime.now(UTC)
        values: dict[str, Any] = {
            "status": status.value,
            "lease_owner": None,
            "lease_expires_at": None,
            "last_error": error,
            "updated_at": moment,
        }
        if available_at is not None:
            values["available_at"] = available_at
        if status is OutboxStatus.DELIVERED:
            values["delivered_at"] = moment

        result = await self._session.execute(
            update(OutboxMessage)
            .where(
                OutboxMessage.id == outbox_id,
                OutboxMessage.status == OutboxStatus.LEASED.value,
                OutboxMessage.lease_owner == lease_owner,
            )
            .values(**values)
        )
        return bool(rows_affected(result))

    async def due_outbox_ids(
        self, *, limit: int = 100, now: datetime | None = None
    ) -> list[uuid.UUID]:
        """Entries whose backoff has elapsed, for the recovery sweep."""
        moment = now or datetime.now(UTC)
        rows = await self._session.scalars(
            select(OutboxMessage.id)
            .where(
                OutboxMessage.status.in_(
                    [OutboxStatus.PENDING.value, OutboxStatus.RETRY_WAIT.value]
                ),
                OutboxMessage.available_at <= moment,
            )
            .order_by(OutboxMessage.available_at)
            .limit(limit)
        )
        return list(rows)

    async def release_expired_outbox_leases(
        self, *, limit: int = 100, now: datetime | None = None
    ) -> list[uuid.UUID]:
        """Return abandoned entries to `pending`.

        A worker that died mid-delivery leaves a lease nobody will settle. The
        attempt it consumed is not refunded, so a message that repeatedly kills
        its worker still reaches the dead-letter queue instead of looping.
        """
        moment = now or datetime.now(UTC)
        stale = (
            select(OutboxMessage.id)
            .where(
                OutboxMessage.status == OutboxStatus.LEASED.value,
                OutboxMessage.lease_expires_at.is_not(None),
                OutboxMessage.lease_expires_at <= moment,
            )
            .order_by(OutboxMessage.lease_expires_at)
            .limit(limit)
            .scalar_subquery()
        )
        result = await self._session.execute(
            update(OutboxMessage)
            .where(OutboxMessage.id.in_(stale))
            .values(
                status=OutboxStatus.PENDING.value,
                lease_owner=None,
                lease_expires_at=None,
                available_at=moment,
                updated_at=moment,
            )
            .returning(OutboxMessage.id)
        )
        return list(result.scalars())

    # --- dead letters -----------------------------------------------------

    async def insert_dead_letter(self, dead: DeadLetter) -> DeadLetter | None:
        values = {
            column.name: getattr(dead, column.name)
            for column in DeadLetter.__table__.columns
            if getattr(dead, column.name, None) is not None
        }
        result = await self._session.execute(
            pg_insert(DeadLetter)
            .values(**values)
            .on_conflict_do_nothing(constraint="uq_dead_letters_message_id")
            .returning(DeadLetter)
        )
        stored: DeadLetter | None = result.scalar_one_or_none()
        return stored

    async def list_dead_letters(
        self,
        workspace_id: uuid.UUID,
        *,
        include_replayed: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[DeadLetter], int]:
        base: Select[tuple[DeadLetter]] = select(DeadLetter).where(
            DeadLetter.workspace_id == workspace_id
        )
        if not include_replayed:
            base = base.where(DeadLetter.replayed_at.is_(None))

        total = await self._session.scalar(select(func.count()).select_from(base.subquery()))
        page = await self._session.scalars(
            base.order_by(DeadLetter.failed_at.desc()).limit(limit).offset(offset)
        )
        return page.all(), int(total or 0)

    async def get_dead_letter(
        self, workspace_id: uuid.UUID, dead_letter_id: uuid.UUID
    ) -> DeadLetter | None:
        found: DeadLetter | None = await self._session.scalar(
            select(DeadLetter).where(
                DeadLetter.id == dead_letter_id, DeadLetter.workspace_id == workspace_id
            )
        )
        return found

    async def mark_replayed(
        self, dead_letter_id: uuid.UUID, *, now: datetime | None = None
    ) -> bool:
        """Claim a dead letter for replay. False means someone else replayed it."""
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            update(DeadLetter)
            .where(DeadLetter.id == dead_letter_id, DeadLetter.replayed_at.is_(None))
            .values(replayed_at=moment, updated_at=moment)
        )
        return bool(rows_affected(result))

    async def reopen_for_replay(
        self,
        message_id: uuid.UUID,
        *,
        max_attempts: int,
        now: datetime | None = None,
    ) -> bool:
        """Return a dead-lettered message and its outbox entry to `pending`.

        The attempt counter is reset because a replay is an operator decision to
        try again, not a continuation of the run that gave up.
        """
        moment = now or datetime.now(UTC)
        reopened = await self._session.execute(
            update(AgentMessage)
            .where(
                AgentMessage.id == message_id,
                AgentMessage.status == MessageStatus.DEAD_LETTER.value,
            )
            .values(status=MessageStatus.PENDING.value, last_error=None, updated_at=moment)
        )
        if not rows_affected(reopened):
            return False

        await self._session.execute(
            update(OutboxMessage)
            .where(OutboxMessage.message_id == message_id)
            .values(
                status=OutboxStatus.PENDING.value,
                attempt=0,
                max_attempts=max_attempts,
                available_at=moment,
                lease_owner=None,
                lease_expires_at=None,
                last_error=None,
                updated_at=moment,
            )
        )
        return True


__all__ = ["MessagingRepository"]
