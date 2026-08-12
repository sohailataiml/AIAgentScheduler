"""Long-polling ingress for local development.

    python -m yuno.channels.telegram.poller

Telegram will not deliver a webhook to `localhost`, and neither will it run
`getUpdates` while a webhook is registered. So this process deletes the webhook
first - explicitly, rather than discovering the conflict one failed poll at a
time - and then reads updates in a loop.

Every update goes through `ingest_update`, the same function the webhook
endpoint calls. Deduplication, guardrails, command routing, and the ordering of
the commit against the enqueue are therefore identical in both modes. If they
were not, "works with the poller" would tell you nothing about production.

The cursor lives in `channel_connections.poll_offset` in PostgreSQL, advanced
only after the batch has been committed. A crash mid-batch re-reads updates that
are already in the ledger, where the unique constraint discards them.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
from typing import Any

from yuno.channels.base import ChannelError
from yuno.channels.registry import build_channel_adapter
from yuno.channels.telegram.adapter import TelegramAdapter
from yuno.channels.telegram.protocol import CHANNEL
from yuno.core.config import Settings, get_settings
from yuno.core.logging import configure_logging, get_logger
from yuno.db.repositories.channel import ChannelRepository
from yuno.db.session import dispose_engine, unit_of_work
from yuno.services.bootstrap import ensure_local_workspace

logger = get_logger("yuno.channel.poller")

ERROR_BACKOFF_SECONDS = 5.0
"""Pause after a failed poll, so an outage does not become a hot loop."""


class TelegramPoller:
    """Reads updates in a loop and hands each one to the shared ingress."""

    def __init__(self, settings: Settings, adapter: TelegramAdapter) -> None:
        self._settings = settings
        self._adapter = adapter
        self._stopping = asyncio.Event()

    def stop(self) -> None:
        self._stopping.set()

    async def prepare(self) -> int:
        """Remove any webhook and read the stored cursor.

        Telegram answers `getUpdates` with a 409 while a webhook is registered.
        Clearing it up front turns a confusing repeated error into one
        deliberate action at startup.
        """
        try:
            await self._adapter.unregister_webhook()
            logger.info("poller.webhook_cleared")
        except ChannelError as failure:
            logger.warning("poller.webhook_clear_failed", reason=failure.reason)

        async with unit_of_work() as session:
            repository = ChannelRepository(session)
            connection = await repository.get_connection(self._settings.local_workspace_id, CHANNEL)
            if connection is None:
                logger.warning(
                    "poller.not_connected",
                    detail="Connect the channel in the console first, or nothing will be routed.",
                )
                return 0
            await repository.update_connection(
                connection.id, mode="polling", webhook_registered=False
            )
            return int(connection.poll_offset)

    async def run(self) -> None:
        offset = await self.prepare()
        logger.info(
            "poller.started", offset=offset, timeout=self._settings.telegram_poll_timeout_seconds
        )

        while not self._stopping.is_set():
            try:
                updates = await self._adapter.fetch_updates(
                    offset=offset,
                    timeout_seconds=self._settings.telegram_poll_timeout_seconds,
                )
            except ChannelError as failure:
                logger.warning("poller.get_updates_failed", reason=failure.reason)
                await self._sleep(failure.retry_after_seconds or ERROR_BACKOFF_SECONDS)
                continue
            except Exception as failure:  # noqa: BLE001 - the loop must survive
                logger.error("poller.unexpected_error", error=type(failure).__name__)
                await self._sleep(ERROR_BACKOFF_SECONDS)
                continue

            if not updates:
                continue

            for update in updates:
                await self._handle(update)
                # Telegram acknowledges everything below `offset`, so this only
                # moves once the update is committed to the ledger.
                offset = max(offset, int(update.get("update_id", 0)) + 1)

            await self._persist_offset(offset)

        logger.info("poller.stopped", offset=offset)

    async def _handle(self, update: dict[str, Any]) -> None:
        from yuno.api.routes.integrations import ingest_update

        try:
            async with unit_of_work() as session:
                outcome = await ingest_update(
                    update,
                    session=session,
                    settings=self._settings,
                    workspace_id=self._settings.local_workspace_id,
                )
            logger.info(
                "poller.update",
                update_id=update.get("update_id"),
                status=outcome.get("status"),
                reason=outcome.get("reason", ""),
            )
        except Exception as failure:  # noqa: BLE001 - one bad update must not stop the loop
            logger.error(
                "poller.ingest_failed",
                update_id=update.get("update_id"),
                error=type(failure).__name__,
            )

    async def _persist_offset(self, offset: int) -> None:
        async with unit_of_work() as session:
            repository = ChannelRepository(session)
            connection = await repository.get_connection(self._settings.local_workspace_id, CHANNEL)
            if connection is not None:
                await repository.advance_poll_offset(connection.id, offset=offset)

    async def _sleep(self, seconds: float) -> None:
        """Wait, but wake immediately on shutdown."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stopping.wait(), timeout=seconds)


async def main() -> int:  # pragma: no cover - process entry point
    settings = get_settings()
    configure_logging(settings, service_name="yuno-telegram-poller")

    if not settings.telegram_bot_token:
        logger.error(
            "poller.no_token",
            detail=(
                "TELEGRAM_BOT_TOKEN is empty. The poller needs a real bot; the "
                "simulated adapter has nothing to poll."
            ),
        )
        return 1

    adapter = build_channel_adapter(settings)
    if not isinstance(adapter, TelegramAdapter):
        logger.error("poller.wrong_adapter", adapter=type(adapter).__name__)
        return 1

    await ensure_local_workspace(settings)
    poller = TelegramPoller(settings, adapter)

    loop = asyncio.get_running_loop()
    for signal_name in ("SIGINT", "SIGTERM"):
        received = getattr(signal, signal_name, None)
        if received is not None:
            with contextlib.suppress(NotImplementedError):
                # Windows has no signal handler support in the proactor loop;
                # Ctrl-C still raises KeyboardInterrupt there.
                loop.add_signal_handler(received, poller.stop)

    try:
        await poller.run()
    except KeyboardInterrupt:  # pragma: no cover
        poller.stop()
    finally:
        await adapter.aclose()
        await dispose_engine()
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(asyncio.run(main()))
