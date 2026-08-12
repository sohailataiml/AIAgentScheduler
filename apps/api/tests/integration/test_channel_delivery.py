"""Outbound channel delivery: leases, retries, dead letters, and replay.

Every behaviour here depends on a conditional UPDATE or a lease expiring, so
none of it can be tested without a real database. The adapter is a stub whose
failures are chosen by the test - the point is the state machine around the
send, not the Bot API, which `tests/unit/test_telegram_adapter.py` covers.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.integration.conftest import WORKSPACE_ID
from yuno.channels.base import (
    ChannelError,
    ChannelHealth,
    ChannelRejected,
    ChannelUnavailable,
    OutboundMessage,
    SendResult,
)
from yuno.core.ids import new_id
from yuno.db.models.workflow import ChannelOutput
from yuno.db.repositories.channel import ChannelRepository
from yuno.domain.enums import ChannelOutputStatus
from yuno.services.channel_delivery import ChannelSettlement, claim, send

pytestmark = pytest.mark.integration


@dataclass
class StubAdapter:
    """A channel adapter whose outcome the test chooses."""

    failure: ChannelError | None = None
    sent: list[OutboundMessage] = field(default_factory=list)
    simulated: bool = False

    @property
    def channel(self) -> str:
        return "telegram"

    async def health(self) -> ChannelHealth:
        return ChannelHealth("telegram", True)

    async def send(self, message: OutboundMessage) -> SendResult:
        if self.failure is not None:
            raise self.failure
        self.sent.append(message)
        return SendResult(
            external_message_id=f"m-{len(self.sent)}", segments=1, simulated=self.simulated
        )

    async def signal_activity(self, chat_id: str) -> None:
        return None

    async def aclose(self) -> None:
        return None


async def queue_output(
    session: AsyncSession,
    *,
    body: str = "the answer",
    destination: str = "555",
    max_attempts: int = 3,
    available_at: datetime | None = None,
) -> uuid.UUID:
    output = ChannelOutput(
        id=new_id(),
        workspace_id=WORKSPACE_ID,
        run_id=None,
        run_node_id=None,
        channel="telegram",
        destination=destination,
        body=body,
        status=ChannelOutputStatus.PENDING.value,
        dedupe_key=f"telegram:test:{new_id()}",
        available_at=available_at or datetime.now(UTC),
        max_attempts=max_attempts,
    )
    stored = await ChannelRepository(session).insert_output(output)
    assert stored is not None
    await session.commit()
    return stored.id


async def attempt(
    session_factory: async_sessionmaker[AsyncSession],
    output_id: uuid.UUID,
    adapter: StubAdapter,
    *,
    lease_seconds: int = 60,
) -> str:
    """One full attempt, in the three phases the worker uses."""
    owner = new_id()
    async with session_factory() as session:
        claimed = await claim(session, output_id, lease_owner=owner, lease_seconds=lease_seconds)
        await session.commit()
    if claimed is None:
        return "skipped"

    failure: ChannelError | None = None
    result = None
    try:
        result = await send(adapter, claimed)
    except ChannelError as channel_failure:
        failure = channel_failure

    async with session_factory() as session:
        settlement = ChannelSettlement(session, lease_owner=owner)
        outcome = (
            await settlement.failed(claimed, failure)
            if failure is not None
            else await settlement.succeeded(claimed, result)
        )
        await session.commit()
    return outcome.status


async def read(session: AsyncSession, output_id: uuid.UUID) -> ChannelOutput:
    row = await session.scalar(select(ChannelOutput).where(ChannelOutput.id == output_id))
    assert row is not None
    await session.refresh(row)
    return row


class TestSuccessfulDelivery:
    async def test_sends_and_marks_it_sent(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        output_id = await queue_output(session)
        adapter = StubAdapter()

        assert await attempt(session_factory, output_id, adapter) == "sent"

        row = await read(session, output_id)
        assert row.status == ChannelOutputStatus.SENT.value
        assert row.sent_at is not None
        assert row.external_message_id == "m-1"
        assert adapter.sent[0].text == "the answer"

    async def test_a_second_attempt_after_success_does_nothing(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        # A redelivered job must not send the same reply twice.
        output_id = await queue_output(session)
        adapter = StubAdapter()

        assert await attempt(session_factory, output_id, adapter) == "sent"
        assert await attempt(session_factory, output_id, adapter) == "skipped"

        assert len(adapter.sent) == 1

    async def test_a_simulated_send_says_so_durably(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        # A message that never left the building must not be mistakable for one
        # that did.
        output_id = await queue_output(session)

        await attempt(session_factory, output_id, StubAdapter(simulated=True))

        assert (await read(session, output_id)).simulated is True

    async def test_an_output_with_no_destination_fails_clearly(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        # A console-started run has no chat to answer; "chat not found" from the
        # provider would be a much worse explanation than this.
        output_id = await queue_output(session, destination="")

        assert await attempt(session_factory, output_id, StubAdapter()) == "dead_letter"

        row = await read(session, output_id)
        assert row.error_message is not None
        assert "no destination" in row.error_message


class TestRetries:
    async def test_a_transient_failure_backs_off_and_retries(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        output_id = await queue_output(session)
        adapter = StubAdapter(failure=ChannelUnavailable("telegram is down"))

        assert await attempt(session_factory, output_id, adapter) == "retry"

        row = await read(session, output_id)
        assert row.status == ChannelOutputStatus.RETRY_WAIT.value
        assert row.attempt == 1
        assert row.available_at is not None
        assert row.available_at > datetime.now(UTC)

    async def test_a_backing_off_output_cannot_be_claimed_early(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        output_id = await queue_output(session)
        await attempt(session_factory, output_id, StubAdapter(failure=ChannelUnavailable("down")))

        # An eager sweep must not defeat the backoff it just set.
        assert await attempt(session_factory, output_id, StubAdapter()) == "skipped"

    async def test_the_provider_retry_hint_wins_over_our_backoff(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        # Undercutting a stated `retry_after` just earns another rate limit.
        output_id = await queue_output(session)
        adapter = StubAdapter(
            failure=ChannelUnavailable(
                "rate limited", reason="rate_limited", retry_after_seconds=300
            )
        )

        await attempt(session_factory, output_id, adapter)

        row = await read(session, output_id)
        assert row.available_at is not None
        assert row.available_at > datetime.now(UTC) + timedelta(seconds=240)

    async def test_an_absurd_retry_hint_is_capped(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        # An hour-long park is worse than a dead letter an operator can see.
        output_id = await queue_output(session)
        adapter = StubAdapter(
            failure=ChannelUnavailable("rate limited", retry_after_seconds=86_400)
        )

        await attempt(session_factory, output_id, adapter)

        row = await read(session, output_id)
        assert row.available_at is not None
        assert row.available_at < datetime.now(UTC) + timedelta(seconds=1000)

    async def test_a_permanent_refusal_dead_letters_immediately(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        # Retrying a blocked bot five times only delays the dead letter.
        output_id = await queue_output(session, max_attempts=5)
        adapter = StubAdapter(failure=ChannelRejected("bot was blocked by the user"))

        assert await attempt(session_factory, output_id, adapter) == "dead_letter"

        row = await read(session, output_id)
        assert row.status == ChannelOutputStatus.DEAD_LETTER.value
        assert row.attempt == 1

    async def test_exhausting_attempts_dead_letters(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        # `max_attempts` counts attempts, not retries: with two, the second
        # failure is the last one and dead-letters rather than backing off
        # again. A third job then finds nothing left to claim.
        output_id = await queue_output(session, max_attempts=2)
        adapter = StubAdapter(failure=ChannelUnavailable("down"))

        outcomes = []
        for _ in range(3):
            # Clear the backoff so the test does not have to wait it out.
            async with session_factory() as session_for_reset:
                await session_for_reset.execute(
                    ChannelOutput.__table__.update()
                    .where(ChannelOutput.id == output_id)
                    .values(available_at=datetime.now(UTC))
                )
                await session_for_reset.commit()
            outcomes.append(await attempt(session_factory, output_id, adapter))

        assert outcomes == ["retry", "dead_letter", "skipped"]
        row = await read(session, output_id)
        assert row.status == ChannelOutputStatus.DEAD_LETTER.value
        assert row.attempt == 2


class TestLeaseRecovery:
    async def test_an_expired_lease_returns_the_output_to_pending(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        output_id = await queue_output(session)
        async with session_factory() as claiming:
            await claim(claiming, output_id, lease_owner=new_id(), lease_seconds=-1)
            await claiming.commit()

        reclaimed = await ChannelRepository(session).release_expired_output_leases()
        await session.commit()

        assert output_id in reclaimed
        assert (await read(session, output_id)).status == ChannelOutputStatus.PENDING.value

    async def test_recovery_does_not_refund_the_consumed_attempt(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        # A message whose send reliably kills its worker must still reach the
        # dead-letter state rather than cycling forever.
        output_id = await queue_output(session)
        async with session_factory() as claiming:
            await claim(claiming, output_id, lease_owner=new_id(), lease_seconds=-1)
            await claiming.commit()

        await ChannelRepository(session).release_expired_output_leases()
        await session.commit()

        assert (await read(session, output_id)).attempt == 1

    async def test_a_live_lease_is_left_alone(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        output_id = await queue_output(session)
        async with session_factory() as claiming:
            await claim(claiming, output_id, lease_owner=new_id(), lease_seconds=300)
            await claiming.commit()

        assert await ChannelRepository(session).release_expired_output_leases() == []

    async def test_settling_with_the_wrong_owner_changes_nothing(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        # A worker whose lease expired mid-send must not overwrite the state of
        # whichever worker now owns the row.
        output_id = await queue_output(session)
        async with session_factory() as claiming:
            claimed = await claim(claiming, output_id, lease_owner=new_id(), lease_seconds=300)
            await claiming.commit()
        assert claimed is not None

        settlement = ChannelSettlement(session, lease_owner=new_id())
        outcome = await settlement.succeeded(claimed, SendResult(external_message_id="x"))
        await session.commit()

        assert outcome.status == "skipped"
        assert (await read(session, output_id)).status == ChannelOutputStatus.LEASED.value


class TestSweep:
    async def test_finds_a_pending_output_whose_enqueue_was_lost(
        self, session: AsyncSession
    ) -> None:
        output_id = await queue_output(session)

        due = await ChannelRepository(session).due_output_ids()

        assert output_id in due

    async def test_does_not_find_one_that_is_still_backing_off(self, session: AsyncSession) -> None:
        output_id = await queue_output(
            session, available_at=datetime.now(UTC) + timedelta(minutes=5)
        )

        assert output_id not in await ChannelRepository(session).due_output_ids()

    async def test_does_not_find_a_sent_output(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        output_id = await queue_output(session)
        await attempt(session_factory, output_id, StubAdapter())

        assert output_id not in await ChannelRepository(session).due_output_ids()

    async def test_ignores_a_row_that_predates_the_delivery_worker(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        """A Milestone 2 row has no `available_at` and must stay untouched.

        The first draft of the 0004 migration backfilled it, which queued
        historical replies: conversations that ended days ago, and console runs
        with no chat at all, which then dead-lettered en masse and made a
        working system look broken on its first boot after an upgrade.
        """
        output = ChannelOutput(
            id=new_id(),
            workspace_id=WORKSPACE_ID,
            run_id=None,
            run_node_id=None,
            channel="telegram",
            destination="",
            body="recorded long before anything could send it",
            status=ChannelOutputStatus.PENDING.value,
            dedupe_key=f"telegram:legacy:{new_id()}",
            available_at=None,
        )
        stored = await ChannelRepository(session).insert_output(output)
        assert stored is not None
        await session.commit()

        assert stored.id not in await ChannelRepository(session).due_output_ids()
        # And it cannot be claimed even if a job somehow named it directly.
        assert await attempt(session_factory, stored.id, StubAdapter()) == "skipped"


class TestReplay:
    async def test_a_dead_letter_can_be_returned_to_the_queue(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        output_id = await queue_output(session, max_attempts=1)
        await attempt(session_factory, output_id, StubAdapter(failure=ChannelRejected("blocked")))

        reopened = await ChannelRepository(session).reopen_output(output_id, max_attempts=3)
        await session.commit()

        assert reopened is True
        row = await read(session, output_id)
        assert row.status == ChannelOutputStatus.PENDING.value
        # An operator's decision to try again is not a continuation of the
        # attempts that gave up.
        assert row.attempt == 0
        assert row.error_message is None

    async def test_a_replayed_output_then_delivers(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        output_id = await queue_output(session, max_attempts=1)
        await attempt(session_factory, output_id, StubAdapter(failure=ChannelRejected("blocked")))
        await ChannelRepository(session).reopen_output(output_id, max_attempts=3)
        await session.commit()

        assert await attempt(session_factory, output_id, StubAdapter()) == "sent"

    async def test_replaying_a_sent_output_is_refused(
        self, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        # Otherwise a double-click on Replay sends the message a second time.
        output_id = await queue_output(session)
        await attempt(session_factory, output_id, StubAdapter())

        assert await ChannelRepository(session).reopen_output(output_id, max_attempts=3) is False
