"""Opt-in smoke test against a real OpenClaw gateway.

Skipped unless `OPENCLAW_LIVE_BASE_URL` is set, because CI has no gateway, no
model credentials, and no business spending someone's tokens on every push. The
doubles in `test_openclaw_adapter.py` and `test_openclaw_contract.py` cover the
adapter's logic exhaustively; what only a live gateway can tell us is whether
the *real* thing still speaks the dialect recorded in `README.md`.

Run it against a gateway with the responses endpoint enabled:

    OPENCLAW_LIVE_BASE_URL=http://127.0.0.1:18789 \
    OPENCLAW_LIVE_TOKEN=... \
    OPENCLAW_LIVE_AGENT_ID=main \
      node scripts/py.mjs -m pytest tests/runtimes/test_openclaw_live.py -v

A failure here means the pin has drifted. Re-read the shipped docs, update
`README.md` and the ADR, then fix the adapter - in that order.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest

from yuno.runtimes.base import (
    ModelSettings,
    RuntimeCompleted,
    RuntimeContext,
    RuntimeStarted,
    RuntimeTextDelta,
    TraceContext,
)
from yuno.runtimes.openclaw.adapter import OpenClawRuntimeAdapter
from yuno.runtimes.openclaw.transport import OpenClawTransport

pytestmark = [pytest.mark.anyio, pytest.mark.live]

BASE_URL = os.environ.get("OPENCLAW_LIVE_BASE_URL", "")
TOKEN = os.environ.get("OPENCLAW_LIVE_TOKEN", "")
AGENT_ID = os.environ.get("OPENCLAW_LIVE_AGENT_ID", "main")

pytestmark.append(
    pytest.mark.skipif(
        not BASE_URL,
        reason="OPENCLAW_LIVE_BASE_URL is not set; the live gateway smoke test is opt-in",
    )
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def adapter() -> OpenClawRuntimeAdapter:
    transport = OpenClawTransport(base_url=BASE_URL, token=TOKEN, timeout_seconds=120)
    return OpenClawRuntimeAdapter(transport)


def context() -> RuntimeContext:
    return RuntimeContext(
        execution_id="live-smoke-1",
        agent_id="00000000-0000-0000-0000-0000000000aa",
        agent_slug=AGENT_ID,
        agent_name="Live smoke",
        persona_prompt="Answer in exactly one short sentence.",
        model=ModelSettings(model="default", temperature=0.0),
        input_text="Reply with the single word: ready",
        deadline_at=datetime.now(UTC) + timedelta(minutes=2),
        trace=TraceContext(correlation_id="live-smoke"),
    )


async def test_the_gateway_is_healthy(adapter: OpenClawRuntimeAdapter) -> None:
    health = await adapter.health()

    assert health.healthy, f"gateway is not healthy: {health.detail}"


async def test_a_real_turn_streams_and_completes(
    adapter: OpenClawRuntimeAdapter,
) -> None:
    """The whole contract, end to end, against a real model.

    Asserts shape rather than content: what the model says is its business, and
    an assertion on wording would fail for the wrong reason.
    """
    events = [event async for event in adapter.execute_turn(context())]

    assert isinstance(events[0], RuntimeStarted)
    assert isinstance(events[-1], RuntimeCompleted)
    assert any(isinstance(event, RuntimeTextDelta) for event in events)

    completed = events[-1]
    assert completed.output_data["provider"] == "openclaw"
    assert len(completed.output_data["workspaceDigest"]) == 64
    assert completed.output_text.strip(), "the model returned no text at all"
