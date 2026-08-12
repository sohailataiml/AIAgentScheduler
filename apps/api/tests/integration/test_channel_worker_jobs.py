"""The channel delivery jobs, exercised the way the worker calls them.

The service underneath is covered by `test_channel_delivery.py`. What these add
is the *job boundary*: three transactions around one network call, an adapter
that raises something unexpected, and two sweeps that would silently strand
every reply if they enqueued nothing.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.integration.conftest import WORKSPACE_ID
from yuno.channels.base import (
    ChannelError,
    ChannelHealth,
    ChannelRejected,
    ChannelUnavailable,
    OutboundMessage,
    SendResult,
)
from yuno.core.config import Settings
from yuno.core.ids import new_id
from yuno.db.models.workflow import ChannelOutput
from yuno.db.repositories.channel import ChannelRepository
from yuno.domain.enums import ChannelOutputStatus
from yuno.workers.jobs.channels import (
    recover_channel_output_leases,
    send_channel_output,
    signal_channel_activity,
    sweep_due_channel_outputs,
)

pytestmark = pytest.mark.integration


@dataclass
class RecordingAdapter:
    """A channel adapter the test drives."""

    failure: BaseException | None = None
    sent: list[OutboundMessage] = field(default_factory=list)
    typed: list[str] = field(default_factory=list)

    @property
    def channel(self) -> str:
        return "telegram"

    async def health(self) -> ChannelHealth:
        return ChannelHealth("telegram", True)

    async def send(self, message: OutboundMessage) -> SendResult:
        if self.failure is not None:
            raise self.failure
        self.sent.append(message)
        return SendResult(external_message_id=f"m-{len(self.sent)}", segments=1)

    async def signal_activity(self, chat_id: str) -> None:
        if self.failure is not None:
            raise self.failure
        self.typed.append(chat_id)

    async def aclose(self) -> None:
        return None


@pytest.fixture
def adapter(monkeypatch: pytest.MonkeyPatch) -> RecordingAdapter:
    """Replace the process-wide adapter for the duration of one test."""
    stub = RecordingAdapter()
    monkeypatch.setattr(
        "yuno.workers.jobs.channels.get_channel_adapter", lambda *_args, **_kwargs: stub
    )
    return stub


def job_context(settings: Settings) -> dict[Any, Any]:
    """What ARQ threads through a job: the settings its startup resolved."""
    return {"settings": settings}


async def queue_output(
    session: AsyncSession,
    *,
    destination: str = "555",
    available_at: datetime | None = None,
    max_attempts: int = 3,
) -> uuid.UUID:
    output = ChannelOutput(
        id=new_id(),
        workspace_id=WORKSPACE_ID,
        run_id=None,
        run_node_id=None,
        channel="telegram",
        destination=destination,
        body="the answer",
        status=ChannelOutputStatus.PENDING.value,
        dedupe_key=f"telegram:job:{new_id()}",
        available_at=available_at or datetime.now(UTC),
        max_attempts=max_attempts,
    )
    stored = await ChannelRepository(session).insert_output(output)
    assert stored is not None
    await session.commit()
    return stored.id


async def read(session: AsyncSession, output_id: uuid.UUID) -> ChannelOutput:
    row = await session.scalar(select(ChannelOutput).where(ChannelOutput.id == output_id))
    assert row is not None
    await session.refresh(row)
    return row


class TestSendChannelOutput:
    async def test_sends_and_settles(
        self, session: AsyncSession, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        output_id = await queue_output(session)

        outcome = await send_channel_output(job_context(integration_settings), str(output_id))

        assert outcome == "sent"
        assert adapter.sent[0].chat_id == "555"
        assert (await read(session, output_id)).status == ChannelOutputStatus.SENT.value

    async def test_a_redelivered_job_sends_nothing(
        self, session: AsyncSession, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        # ARQ delivers at least once; the conditional claim is what makes that
        # safe on top of a real network send.
        output_id = await queue_output(session)

        first = await send_channel_output(job_context(integration_settings), str(output_id))
        second = await send_channel_output(job_context(integration_settings), str(output_id))

        assert (first, second) == ("sent", "skipped")
        assert len(adapter.sent) == 1

    async def test_a_transient_failure_becomes_a_retry(
        self, session: AsyncSession, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        adapter.failure = ChannelUnavailable("telegram is down")
        output_id = await queue_output(session)

        outcome = await send_channel_output(job_context(integration_settings), str(output_id))

        assert outcome == "retry"
        assert (await read(session, output_id)).status == ChannelOutputStatus.RETRY_WAIT.value

    async def test_a_permanent_refusal_dead_letters(
        self, session: AsyncSession, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        adapter.failure = ChannelRejected("bot was blocked by the user")
        output_id = await queue_output(session)

        outcome = await send_channel_output(job_context(integration_settings), str(output_id))

        assert outcome == "dead_letter"

    async def test_an_adapter_bug_does_not_strand_the_lease(
        self, session: AsyncSession, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        """An unexpected exception must still settle the row.

        Without the catch-all the lease would be held until it expired and the
        recovery sweep found it - turning a bug into a delay nobody can explain.
        """
        adapter.failure = RuntimeError("an adapter bug nobody anticipated")
        output_id = await queue_output(session)

        outcome = await send_channel_output(job_context(integration_settings), str(output_id))

        assert outcome == "retry"
        row = await read(session, output_id)
        assert row.status == ChannelOutputStatus.RETRY_WAIT.value
        assert row.lease_owner is None
        assert row.error_message is not None
        assert "RuntimeError" in row.error_message

    async def test_a_job_for_a_row_that_is_not_due_does_nothing(
        self, session: AsyncSession, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        output_id = await queue_output(
            session, available_at=datetime.now(UTC) + timedelta(minutes=10)
        )

        assert await send_channel_output(job_context(integration_settings), str(output_id)) == (
            "skipped"
        )
        assert adapter.sent == []

    async def test_an_output_with_no_destination_dead_letters_with_an_explanation(
        self, session: AsyncSession, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        output_id = await queue_output(session, destination="")

        assert await send_channel_output(job_context(integration_settings), str(output_id)) == (
            "dead_letter"
        )
        row = await read(session, output_id)
        assert row.error_message is not None
        assert "no destination" in row.error_message
        assert adapter.sent == []


class TestSweeps:
    async def test_the_sweep_finds_and_enqueues_a_due_output(
        self, session: AsyncSession, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        # A sweep that enqueued nothing would pass every service test and still
        # leave every reply stranded.
        await queue_output(session)

        assert await sweep_due_channel_outputs(job_context(integration_settings)) >= 1

    async def test_the_sweep_ignores_a_backing_off_output(
        self, session: AsyncSession, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        await queue_output(session, available_at=datetime.now(UTC) + timedelta(minutes=10))

        assert await sweep_due_channel_outputs(job_context(integration_settings)) == 0

    async def test_lease_recovery_returns_an_abandoned_send(
        self, session: AsyncSession, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        output_id = await queue_output(session)
        await ChannelRepository(session).claim_output(
            output_id, lease_owner=new_id(), lease_seconds=-1
        )
        await session.commit()

        reclaimed = await recover_channel_output_leases(job_context(integration_settings))

        assert reclaimed >= 1
        row = await read(session, output_id)
        assert row.status == ChannelOutputStatus.PENDING.value
        # The consumed attempt is not refunded, so a message that keeps killing
        # its worker still reaches the dead-letter state.
        assert row.attempt == 1

    async def test_lease_recovery_leaves_a_live_lease_alone(
        self, session: AsyncSession, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        output_id = await queue_output(session)
        await ChannelRepository(session).claim_output(
            output_id, lease_owner=new_id(), lease_seconds=300
        )
        await session.commit()

        assert await recover_channel_output_leases(job_context(integration_settings)) == 0


class TestTypingSignal:
    async def test_shows_the_indicator(
        self, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        assert await signal_channel_activity(job_context(integration_settings), "telegram", "42")
        assert adapter.typed == ["42"]

    async def test_never_fails_a_turn_over_a_cosmetic_hint(
        self, integration_settings: Settings, adapter: RecordingAdapter
    ) -> None:
        adapter.failure = ChannelError("telegram is unhappy")

        assert (
            await signal_channel_activity(job_context(integration_settings), "telegram", "42")
            is False
        )
