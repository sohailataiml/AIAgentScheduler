"""Rolling summary maintenance.

Folding is deterministic and needs no runtime, so it runs on the scheduler
process alongside the other sweeps. Each thread is folded in its own
transaction: a thread that fails to fold does not block the rest, and a crash
mid-pass leaves earlier threads already summarised rather than rolling back
work that was correct.
"""

from __future__ import annotations

from yuno.core.logging import get_logger
from yuno.db.repositories.memory import MemoryRepository
from yuno.db.session import unit_of_work
from yuno.services.memories import MemoryService
from yuno.workers.context import JobContext, settings_from

logger = get_logger("yuno.worker.memory")

KEEP_RECENT_ENTRIES = 6
"""Turns left verbatim after a fold, so the next turn still sees them."""


async def summarise_conversations(ctx: JobContext) -> int:
    """Fold every thread that has grown past its trigger threshold."""
    settings = settings_from(ctx)

    async with unit_of_work() as session:
        threads = await MemoryRepository(session).unsummarised_threads(
            minimum_entries=settings.summary_trigger_messages
        )

    folded = 0
    for workspace_id, agent_id, conversation_id, _entries in threads:
        async with unit_of_work() as session:
            summary = await MemoryService(session, workspace_id=workspace_id).summarise_thread(
                agent_id,
                conversation_id,
                keep_recent=KEEP_RECENT_ENTRIES,
                max_chars=settings.summary_max_chars,
            )
        if summary is not None:
            folded += 1

    if folded:
        logger.info("memory.summary_pass", threads=folded)
    return folded


__all__ = ["KEEP_RECENT_ENTRIES", "summarise_conversations"]
