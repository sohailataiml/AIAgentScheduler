"""Channel connections, the inbound update ledger, and outbound delivery state.

The two concurrency-critical operations here are worth reading closely:

* `record_update` inserts with `ON CONFLICT DO NOTHING` on the provider's own
  update id. Returning `None` means "someone already recorded this", which is
  exactly the signal the caller needs to create no run. Telegram retrying a
  webhook and a poller re-reading its offset both converge here.
* `claim_output` is a conditional UPDATE naming the expected status and taking a
  lease. A redelivered job matches zero rows and does nothing, which is what
  makes at-least-once queue delivery safe on top of a real network send.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.db.models.channel import ChannelConnection, ChannelUpdate
from yuno.db.models.workflow import ChannelOutput
from yuno.db.util import rows_affected
from yuno.domain.enums import ChannelOutputStatus, ChannelStatus


class ChannelRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # --- connections ------------------------------------------------------

    async def get_connection(
        self, workspace_id: uuid.UUID, channel: str
    ) -> ChannelConnection | None:
        found: ChannelConnection | None = await self._session.scalar(
            select(ChannelConnection).where(
                ChannelConnection.workspace_id == workspace_id,
                ChannelConnection.channel == channel,
            )
        )
        return found

    async def get_connection_by_id(
        self, workspace_id: uuid.UUID, connection_id: uuid.UUID
    ) -> ChannelConnection | None:
        found: ChannelConnection | None = await self._session.scalar(
            select(ChannelConnection).where(
                ChannelConnection.id == connection_id,
                ChannelConnection.workspace_id == workspace_id,
            )
        )
        return found

    async def list_connections(self, workspace_id: uuid.UUID) -> Sequence[ChannelConnection]:
        rows = await self._session.scalars(
            select(ChannelConnection)
            .where(ChannelConnection.workspace_id == workspace_id)
            .order_by(ChannelConnection.channel)
        )
        return rows.all()

    async def upsert_connection(
        self, workspace_id: uuid.UUID, channel: str, **values: Any
    ) -> ChannelConnection:
        """Create or update the one connection for this workspace and channel.

        An upsert rather than create-then-update because connecting is
        idempotent by nature: an operator who presses Connect twice, or a
        restart that re-registers a webhook, must converge rather than conflict.
        """
        payload = {"workspace_id": workspace_id, "channel": channel, **values}
        statement = (
            pg_insert(ChannelConnection)
            .values(id=values.pop("id", None) or uuid.uuid4(), **payload)
            .on_conflict_do_update(
                constraint="uq_channel_connections_workspace_channel",
                set_={**values, "updated_at": datetime.now(UTC)},
            )
            .returning(ChannelConnection)
        )
        result = await self._session.execute(statement)
        stored: ChannelConnection = result.scalar_one()
        return stored

    async def update_connection(
        self, connection_id: uuid.UUID, **values: Any
    ) -> ChannelConnection | None:
        if not values:
            return await self._session.get(ChannelConnection, connection_id)
        result = await self._session.execute(
            update(ChannelConnection)
            .where(ChannelConnection.id == connection_id)
            .values(updated_at=datetime.now(UTC), **values)
            .returning(ChannelConnection)
        )
        return result.scalar_one_or_none()

    async def touch_inbound(self, connection_id: uuid.UUID, *, now: datetime) -> None:
        await self._session.execute(
            update(ChannelConnection)
            .where(ChannelConnection.id == connection_id)
            .values(last_inbound_at=now, updated_at=now)
        )

    async def touch_outbound(self, connection_id: uuid.UUID, *, now: datetime) -> None:
        await self._session.execute(
            update(ChannelConnection)
            .where(ChannelConnection.id == connection_id)
            .values(last_outbound_at=now, updated_at=now)
        )

    async def advance_poll_offset(self, connection_id: uuid.UUID, *, offset: int) -> None:
        """Move the poller's cursor forward, never backward.

        The guard is not paranoia: two pollers briefly overlapping during a
        restart would otherwise rewind the cursor and replay a batch. The
        `channel_updates` unique constraint would catch the duplicates anyway,
        but not rewinding is cheaper than deduplicating.
        """
        await self._session.execute(
            update(ChannelConnection)
            .where(
                ChannelConnection.id == connection_id,
                ChannelConnection.poll_offset < offset,
            )
            .values(poll_offset=offset, updated_at=datetime.now(UTC))
        )

    async def active_connection(
        self, workspace_id: uuid.UUID, channel: str
    ) -> ChannelConnection | None:
        connection = await self.get_connection(workspace_id, channel)
        if connection is None or connection.status != ChannelStatus.ACTIVE.value:
            return None
        return connection

    # --- inbound updates --------------------------------------------------

    async def record_update(self, record: ChannelUpdate) -> ChannelUpdate | None:
        """Record an inbound update, or return None if it was already recorded.

        This is the deduplication guarantee in one statement. The caller must
        treat `None` as "do nothing further" - not as an error, and certainly
        not as a reason to start a run.
        """
        values = {
            column.name: getattr(record, column.name)
            for column in ChannelUpdate.__table__.columns
            if getattr(record, column.name, None) is not None
        }
        result = await self._session.execute(
            pg_insert(ChannelUpdate)
            .values(**values)
            .on_conflict_do_nothing(constraint="uq_channel_updates_external_update_id")
            .returning(ChannelUpdate)
        )
        stored: ChannelUpdate | None = result.scalar_one_or_none()
        return stored

    async def attach_run(self, update_id: uuid.UUID, *, run_id: uuid.UUID) -> None:
        await self._session.execute(
            update(ChannelUpdate)
            .where(ChannelUpdate.id == update_id)
            .values(run_id=run_id, updated_at=datetime.now(UTC))
        )

    async def list_updates(
        self,
        workspace_id: uuid.UUID,
        *,
        channel: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[ChannelUpdate], int]:
        base: Select[tuple[ChannelUpdate]] = select(ChannelUpdate).where(
            ChannelUpdate.workspace_id == workspace_id
        )
        if channel is not None:
            base = base.where(ChannelUpdate.channel == channel)

        total = await self._session.scalar(select(func.count()).select_from(base.subquery()))
        page = await self._session.scalars(
            base.order_by(ChannelUpdate.received_at.desc(), ChannelUpdate.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return page.all(), int(total or 0)

    # --- outbound delivery ------------------------------------------------

    async def insert_output(self, output: ChannelOutput) -> ChannelOutput | None:
        """Insert an outbound message, or None when its dedupe key already exists."""
        values = {
            column.name: getattr(output, column.name)
            for column in ChannelOutput.__table__.columns
            if getattr(output, column.name, None) is not None
        }
        result = await self._session.execute(
            pg_insert(ChannelOutput)
            .values(**values)
            .on_conflict_do_nothing(constraint="uq_channel_outputs_dedupe_key")
            .returning(ChannelOutput)
        )
        stored: ChannelOutput | None = result.scalar_one_or_none()
        return stored

    async def get_output(
        self, workspace_id: uuid.UUID, output_id: uuid.UUID
    ) -> ChannelOutput | None:
        found: ChannelOutput | None = await self._session.scalar(
            select(ChannelOutput).where(
                ChannelOutput.id == output_id, ChannelOutput.workspace_id == workspace_id
            )
        )
        return found

    async def claim_output(
        self,
        output_id: uuid.UUID,
        *,
        lease_owner: uuid.UUID,
        lease_seconds: int,
        now: datetime | None = None,
    ) -> ChannelOutput | None:
        """Take ownership of one send attempt.

        None means the row is terminal, leased by a live worker, or still
        backing off - each of which makes a redelivered job a safe no-op.
        """
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            update(ChannelOutput)
            .where(
                ChannelOutput.id == output_id,
                ChannelOutput.status.in_(
                    [ChannelOutputStatus.PENDING.value, ChannelOutputStatus.RETRY_WAIT.value]
                ),
                ChannelOutput.available_at <= moment,
            )
            .values(
                status=ChannelOutputStatus.LEASED.value,
                lease_owner=lease_owner,
                lease_expires_at=moment + timedelta(seconds=lease_seconds),
                attempt=ChannelOutput.attempt + 1,
                updated_at=moment,
            )
            .returning(ChannelOutput)
        )
        return result.scalar_one_or_none()

    async def settle_output(
        self,
        output_id: uuid.UUID,
        *,
        lease_owner: uuid.UUID,
        status: ChannelOutputStatus,
        available_at: datetime | None = None,
        error: str | None = None,
        external_message_id: str = "",
        segments: int = 0,
        simulated: bool = False,
        now: datetime | None = None,
    ) -> bool:
        """Finish one attempt. False means the lease was lost mid-send."""
        moment = now or datetime.now(UTC)
        values: dict[str, Any] = {
            "status": status.value,
            "lease_owner": None,
            "lease_expires_at": None,
            "error_message": error,
            "updated_at": moment,
        }
        if available_at is not None:
            values["available_at"] = available_at
        if status is ChannelOutputStatus.SENT:
            values["sent_at"] = moment
            values["external_message_id"] = external_message_id
            values["segments"] = segments
            values["simulated"] = simulated

        result = await self._session.execute(
            update(ChannelOutput)
            .where(
                ChannelOutput.id == output_id,
                ChannelOutput.status == ChannelOutputStatus.LEASED.value,
                ChannelOutput.lease_owner == lease_owner,
            )
            .values(**values)
        )
        return bool(rows_affected(result))

    async def due_output_ids(
        self, *, limit: int = 50, now: datetime | None = None
    ) -> list[uuid.UUID]:
        """Outputs whose backoff has elapsed, for the recovery sweep."""
        moment = now or datetime.now(UTC)
        rows = await self._session.scalars(
            select(ChannelOutput.id)
            .where(
                ChannelOutput.status.in_(
                    [ChannelOutputStatus.PENDING.value, ChannelOutputStatus.RETRY_WAIT.value]
                ),
                ChannelOutput.available_at <= moment,
            )
            .order_by(ChannelOutput.available_at)
            .limit(limit)
        )
        return list(rows)

    async def release_expired_output_leases(
        self, *, limit: int = 50, now: datetime | None = None
    ) -> list[uuid.UUID]:
        """Return abandoned sends to `pending`.

        The consumed attempt is not refunded, so a message that keeps killing
        its worker still reaches the dead-letter state rather than looping.
        """
        moment = now or datetime.now(UTC)
        stale = (
            select(ChannelOutput.id)
            .where(
                ChannelOutput.status == ChannelOutputStatus.LEASED.value,
                ChannelOutput.lease_expires_at.is_not(None),
                ChannelOutput.lease_expires_at <= moment,
            )
            .order_by(ChannelOutput.lease_expires_at)
            .limit(limit)
            .scalar_subquery()
        )
        result = await self._session.execute(
            update(ChannelOutput)
            .where(ChannelOutput.id.in_(stale))
            .values(
                status=ChannelOutputStatus.PENDING.value,
                lease_owner=None,
                lease_expires_at=None,
                available_at=moment,
                updated_at=moment,
            )
            .returning(ChannelOutput.id)
        )
        return list(result.scalars())

    async def reopen_output(
        self, output_id: uuid.UUID, *, max_attempts: int, now: datetime | None = None
    ) -> bool:
        """Return a dead-lettered or failed send to `pending` for a replay.

        The attempt counter resets because a replay is an operator's decision to
        try again, not a continuation of the attempts that gave up.
        """
        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            update(ChannelOutput)
            .where(
                ChannelOutput.id == output_id,
                ChannelOutput.status.in_(
                    [ChannelOutputStatus.DEAD_LETTER.value, ChannelOutputStatus.FAILED.value]
                ),
            )
            .values(
                status=ChannelOutputStatus.PENDING.value,
                attempt=0,
                max_attempts=max_attempts,
                available_at=moment,
                lease_owner=None,
                lease_expires_at=None,
                error_message=None,
                updated_at=moment,
            )
        )
        return bool(rows_affected(result))

    async def list_outputs(
        self,
        workspace_id: uuid.UUID,
        *,
        statuses: Sequence[str] | None = None,
        channel: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[ChannelOutput], int]:
        base: Select[tuple[ChannelOutput]] = select(ChannelOutput).where(
            ChannelOutput.workspace_id == workspace_id
        )
        if statuses:
            base = base.where(ChannelOutput.status.in_(list(statuses)))
        if channel is not None:
            base = base.where(ChannelOutput.channel == channel)

        total = await self._session.scalar(select(func.count()).select_from(base.subquery()))
        page = await self._session.scalars(
            base.order_by(ChannelOutput.created_at.desc(), ChannelOutput.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return page.all(), int(total or 0)

    async def count_outputs_by_status(self, workspace_id: uuid.UUID) -> dict[str, int]:
        """Delivery queue depth per status, for the operations dashboard."""
        rows = await self._session.execute(
            select(ChannelOutput.status, func.count())
            .where(ChannelOutput.workspace_id == workspace_id)
            .group_by(ChannelOutput.status)
        )
        return {str(status): int(count) for status, count in rows}


__all__ = ["ChannelRepository"]
