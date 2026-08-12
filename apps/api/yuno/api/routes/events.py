"""Server-sent events.

Correctness comes from PostgreSQL, not from Redis:

* Every frame's `id` is the event row's `sequence`.
* A client reconnects with `Last-Event-ID` (or `?after=`) and the endpoint
  replays the missed rows before streaming anything new, so a dropped
  connection never loses an update and never duplicates one.
* Redis pub/sub only wakes the handler early. If the notification is lost, the
  poll interval still delivers the event.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated, Any, TypedDict

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from yuno.api.deps import SessionDep, SettingsDep, WorkspaceIdDep
from yuno.api.mappers import event_to_read
from yuno.core.config import Settings
from yuno.core.errors import NotFoundError
from yuno.core.logging import get_logger
from yuno.db.repositories.event import EventRepository
from yuno.db.repositories.run import RunRepository
from yuno.db.session import unit_of_work
from yuno.domain.event_types import TERMINAL_RUN_EVENTS
from yuno.observability.metrics import SSE_CONNECTIONS
from yuno.services.events import run_channel, workspace_channel

logger = get_logger("yuno.sse")

router = APIRouter(tags=["events"])

BATCH_SIZE = 200
LINGER_AFTER_TERMINAL_SECONDS = 2.0

type WakeUp = Callable[[float], Awaitable[bool]]
"""`await wake(seconds)` -> True if a notification arrived, False on timeout."""


class StreamFrame(TypedDict):
    sequence: int
    type: str
    data: dict[str, Any]


@router.get(
    "/events/stream",
    summary="Stream run events",
    description=(
        "Server-sent events. Reconnect with the `Last-Event-ID` header (or "
        "`after`) to replay everything missed since that sequence number."
    ),
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def stream_events(
    request: Request,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    settings: SettingsDep,
    run_id: Annotated[uuid.UUID | None, Query(alias="runId")] = None,
    after: Annotated[int, Query(ge=0)] = 0,
    tail: Annotated[
        bool,
        Query(
            description=(
                "Start from the current end of the log instead of replaying it. "
                "For a consumer that only needs to know something changed - the "
                "operations dashboard - rather than one rebuilding a timeline."
            )
        ),
    ] = False,
) -> StreamingResponse:
    if run_id is not None:
        run = await RunRepository(session).get_run(workspace_id, run_id)
        if run is None:
            raise NotFoundError("Run not found.", details={"runId": str(run_id)})

    start_after = _resume_point(request, after)
    if tail and start_after == 0:
        # Only when the client has no cursor of its own: a reconnect carries
        # `Last-Event-ID`, and honouring `tail` over it would silently drop the
        # events that arrived while the connection was down.
        start_after = await EventRepository(session).latest_sequence(workspace_id, run_id=run_id)

    return StreamingResponse(
        _event_stream(workspace_id, run_id, start_after, settings),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            # Stops proxies from buffering the stream into uselessness.
            "X-Accel-Buffering": "no",
        },
    )


def _resume_point(request: Request, after: int) -> int:
    """`Last-Event-ID` wins over `after`: the browser sets it automatically."""
    header = request.headers.get("last-event-id")
    if header:
        try:
            return max(after, int(header))
        except ValueError:
            logger.info("sse.invalid_last_event_id")
    return after


async def _event_stream(
    workspace_id: uuid.UUID,
    run_id: uuid.UUID | None,
    after: int,
    settings: Settings,
) -> AsyncIterator[str]:
    SSE_CONNECTIONS.inc()
    cursor = after
    terminal_seen_at: float | None = None

    try:
        async with _wake_ups(workspace_id, run_id) as wake:
            while True:
                events = await _fetch(workspace_id, run_id, cursor)
                for frame in events:
                    cursor = frame["sequence"]
                    yield _frame(frame)
                    if run_id is not None and frame["type"] in TERMINAL_RUN_EVENTS:
                        terminal_seen_at = asyncio.get_running_loop().time()

                if terminal_seen_at is not None:
                    # Give trailing events (a late memory write, a final delta)
                    # a moment to arrive, then close instead of holding the
                    # connection open for a run that has finished.
                    elapsed = asyncio.get_running_loop().time() - terminal_seen_at
                    if elapsed >= LINGER_AFTER_TERMINAL_SECONDS and not events:
                        yield ": run complete\n\n"
                        return

                woke = await wake(settings.sse_poll_interval_seconds)
                if not woke and not events:
                    yield ": keep-alive\n\n"
    except asyncio.CancelledError:  # client disconnected
        raise
    finally:
        SSE_CONNECTIONS.dec()


async def _fetch(
    workspace_id: uuid.UUID, run_id: uuid.UUID | None, after: int
) -> list[StreamFrame]:
    """Read the next page of durable events.

    Uses its own short session so a long-lived stream never pins a connection
    from the request pool between polls.
    """
    async with unit_of_work() as session:
        repository = EventRepository(session)
        rows = (
            await repository.list_for_run(run_id, after_sequence=after, limit=BATCH_SIZE)
            if run_id is not None
            else await repository.list_for_workspace(
                workspace_id, after_sequence=after, limit=BATCH_SIZE
            )
        )
        return [
            StreamFrame(
                sequence=row.sequence,
                type=row.type,
                data=event_to_read(row).model_dump(mode="json", by_alias=True),
            )
            for row in rows
        ]


def _frame(frame: StreamFrame) -> str:
    payload = json.dumps(frame["data"], separators=(",", ":"))
    return f"id: {frame['sequence']}\nevent: {frame['type']}\ndata: {payload}\n\n"


@contextlib.asynccontextmanager
async def _wake_ups(workspace_id: uuid.UUID, run_id: uuid.UUID | None) -> AsyncIterator[WakeUp]:
    """Subscribe to the Redis wake-up channel.

    Yields an `await wake(timeout)` callable that returns True if a
    notification arrived. If Redis is unavailable the callable degrades to a
    plain sleep, so the stream keeps working on polling alone.
    """
    from yuno.core.redis import get_redis

    channel = run_channel(run_id) if run_id is not None else workspace_channel(workspace_id)

    pubsub: Any = None
    try:
        pubsub = get_redis().pubsub()
        await pubsub.subscribe(channel)

        async def wake(seconds: float) -> bool:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=seconds)
            return bool(message)

        yield wake
    except Exception as exc:  # noqa: BLE001 - degrade to polling
        logger.warning("sse.wakeups_unavailable", error=type(exc).__name__)

        async def poll_only(seconds: float) -> bool:
            await asyncio.sleep(seconds)
            return False

        yield poll_only
    finally:
        if pubsub is not None:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe(channel)
                await pubsub.aclose()


__all__ = ["BATCH_SIZE", "router"]
