"""Memory application service.

Memory is bounded, scoped, attributable, inspectable, and deletable. Retrieved
memory is context, never policy: it is passed to the runtime as data and can
never outrank the configured system prompt.

A turn's memory comes from three places, in this order:

1. the conversation's rolling summary, so an old thread costs a fixed amount;
2. durable memories - facts, instructions, operator notes - ranked pinned,
   important, recent;
3. the recent working-memory window of this conversation, in the order it
   happened.

Each has its own budget, so a chatty conversation cannot crowd out a pinned
instruction and a large fact base cannot crowd out what was just said.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from yuno.api.schemas.memory import MemoryCreate
from yuno.core.errors import NotFoundError
from yuno.core.ids import new_id
from yuno.core.logging import get_logger
from yuno.db.models.governance import ConversationSummary
from yuno.db.models.memory import Memory
from yuno.db.repositories.memory import MemoryRepository
from yuno.domain.enums import MemoryKind, MemoryScope, MemorySource
from yuno.domain.policies import MemoryPolicy
from yuno.domain.summaries import fold
from yuno.runtimes.base import MemoryItem, RuntimeMemoryWrite

logger = get_logger("yuno.memories")

MAX_MEMORY_CHARS = 8_000
SUMMARY_BUDGET_RATIO = 0.4
"""Share of a turn's character budget the rolling summary may take."""

MAX_FOLD_PER_PASS = 200


class MemoryService:
    def __init__(self, session: AsyncSession, *, workspace_id: uuid.UUID) -> None:
        self._session = session
        self._workspace_id = workspace_id
        self._memories = MemoryRepository(session)

    async def list_for_agent(
        self,
        agent_id: uuid.UUID,
        *,
        scope: MemoryScope | None = None,
        kind: MemoryKind | None = None,
        conversation_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[Memory], int]:
        return await self._memories.list_for_agent(
            self._workspace_id,
            agent_id,
            scope=scope,
            kind=kind,
            conversation_id=conversation_id,
            limit=limit,
            offset=offset,
        )

    async def create(self, agent_id: uuid.UUID, payload: MemoryCreate) -> Memory:
        memory = Memory(
            id=new_id(),
            workspace_id=self._workspace_id,
            agent_id=agent_id,
            scope=payload.scope.value,
            scope_ref=payload.scope_ref,
            conversation_id=payload.conversation_id,
            kind=payload.kind.value,
            content=payload.content,
            importance=payload.importance,
            pinned=payload.pinned,
            source=MemorySource.OPERATOR.value,
            expires_at=payload.expires_at,
        )
        self._memories.add(memory)
        await self._session.flush()
        return memory

    async def delete(self, memory_id: uuid.UUID) -> None:
        deleted = await self._memories.delete(self._workspace_id, memory_id)
        if not deleted:
            raise NotFoundError("Memory not found.", details={"memoryId": str(memory_id)})

    async def select_for_turn(
        self,
        agent_id: uuid.UUID,
        *,
        policy: MemoryPolicy,
        scope_ref: str = "",
        conversation_id: str = "",
    ) -> list[MemoryItem]:
        """Bounded context for one turn, as runtime-port value objects."""
        if not policy.enabled:
            return []

        items: list[MemoryItem] = []
        budget = policy.max_chars

        if conversation_id:
            summary = await self._memories.get_summary(agent_id, conversation_id)
            if summary is not None and summary.summary.strip():
                allowance = int(policy.max_chars * SUMMARY_BUDGET_RATIO)
                text = summary.summary[:allowance]
                items.append(
                    MemoryItem(
                        id=str(summary.id),
                        kind=MemoryKind.SUMMARY.value,
                        content=text,
                        # Ranked above ordinary memory: it stands in for
                        # everything that was folded away.
                        importance=100,
                    )
                )
                budget -= len(text)

        durable = await self._memories.select_for_turn(
            agent_id,
            scopes=policy.scopes,
            scope_ref=scope_ref,
            conversation_id=conversation_id,
            max_items=policy.max_items,
            max_chars=max(0, budget),
        )
        items.extend(_as_items(durable))
        budget -= sum(len(row.content) for row in durable)

        if conversation_id and policy.conversation_window:
            window = await self._memories.select_conversation_window(
                agent_id,
                conversation_id=conversation_id,
                max_items=policy.conversation_window,
                max_chars=max(0, budget),
            )
            items.extend(_as_items(window))

        return items

    def persist_runtime_writes(
        self,
        agent_id: uuid.UUID,
        writes: Sequence[RuntimeMemoryWrite],
        *,
        policy: MemoryPolicy,
        run_id: uuid.UUID,
        run_node_id: uuid.UUID,
        scope_ref: str = "",
        conversation_id: str = "",
    ) -> list[Memory]:
        """Persist memory the runtime asked to keep, subject to policy.

        Writes are filtered, not trusted: disabled memory, a disallowed kind, or
        an over-long body drops the write rather than widening the policy. The
        runtime can never pin a memory - pinning is an operator decision, and
        letting a turn make it would let an agent make itself unforgettable.
        """
        if not policy.enabled or not policy.allow_runtime_writes:
            return []

        allowed_kinds = {kind.value for kind in policy.writable_kinds}
        allowed_scopes = {scope.value for scope in policy.scopes}

        stored: list[Memory] = []
        for write in writes:
            if write.kind not in allowed_kinds or write.scope not in allowed_scopes:
                continue
            content = write.content.strip()
            if not content or len(content) > MAX_MEMORY_CHARS:
                continue

            memory = Memory(
                id=new_id(),
                workspace_id=self._workspace_id,
                agent_id=agent_id,
                scope=write.scope,
                scope_ref=scope_ref,
                conversation_id=conversation_id,
                kind=write.kind,
                content=content,
                importance=max(0, min(100, write.importance)),
                pinned=False,
                source=MemorySource.RUNTIME.value,
                source_run_id=run_id,
                source_node_id=run_node_id,
            )
            self._memories.add(memory)
            stored.append(memory)
        return stored

    def record_turn(
        self,
        agent_id: uuid.UUID,
        *,
        conversation_id: str,
        input_text: str,
        output_text: str,
        policy: MemoryPolicy,
        run_id: uuid.UUID,
        run_node_id: uuid.UUID,
    ) -> list[Memory]:
        """Append this turn to the conversation as working memory.

        This is what makes a conversation a conversation rather than a series of
        unrelated turns. It is bounded by the same per-memory ceiling as any
        other write, and the summariser folds it away as the thread grows.
        """
        if not policy.enabled or not conversation_id:
            return []

        entries = [("user", input_text), ("agent", output_text)]
        stored: list[Memory] = []
        for role, text in entries:
            body = text.strip()
            if not body:
                continue
            stored.append(
                self._memories.add(
                    Memory(
                        id=new_id(),
                        workspace_id=self._workspace_id,
                        agent_id=agent_id,
                        scope=MemoryScope.CONVERSATION.value,
                        scope_ref=conversation_id,
                        conversation_id=conversation_id,
                        kind=MemoryKind.WORKING.value,
                        content=f"{role}: {body[:MAX_MEMORY_CHARS]}",
                        importance=0,
                        pinned=False,
                        source=MemorySource.RUNTIME.value,
                        source_run_id=run_id,
                        source_node_id=run_node_id,
                    )
                )
            )
        return stored

    # --- summaries --------------------------------------------------------

    async def list_summaries(
        self, *, agent_id: uuid.UUID | None = None, limit: int = 50, offset: int = 0
    ) -> tuple[Sequence[ConversationSummary], int]:
        return await self._memories.list_summaries(
            self._workspace_id, agent_id=agent_id, limit=limit, offset=offset
        )

    async def summarise_thread(
        self,
        agent_id: uuid.UUID,
        conversation_id: str,
        *,
        keep_recent: int,
        max_chars: int,
        now: datetime | None = None,
    ) -> ConversationSummary | None:
        """Fold a thread's older working memory into its rolling summary.

        The newest `keep_recent` entries stay as working memory so the next turn
        still sees them verbatim; everything older is folded and deleted. Doing
        both in one transaction is what makes the operation resumable: either
        the summary covers the entries and they are gone, or neither happened.
        """
        moment = now or datetime.now(UTC)
        entries = await self._memories.thread_entries(
            agent_id, conversation_id, limit=MAX_FOLD_PER_PASS
        )
        foldable = list(entries)[: max(0, len(entries) - keep_recent)]
        if not foldable:
            return None

        summary = await self._memories.get_summary(agent_id, conversation_id)
        if summary is None:
            summary = ConversationSummary(
                id=new_id(),
                workspace_id=self._workspace_id,
                agent_id=agent_id,
                conversation_id=conversation_id,
                summary="",
                message_count=0,
                covered_through_sequence=0,
            )
            self._session.add(summary)

        update = fold(
            summary.summary,
            [row.content for row in foldable],
            max_chars=max_chars,
            previously_folded=0,
        )
        summary.summary = update.summary
        summary.covered_through_sequence += update.folded
        summary.message_count = len(entries) - len(foldable)
        summary.last_summarised_at = moment

        await self._memories.delete_entries([row.id for row in foldable])
        await self._session.flush()
        logger.info(
            "memory.summarised",
            agent_id=str(agent_id),
            conversation_id=conversation_id,
            folded=update.folded,
        )
        return summary


def _as_items(memories: Sequence[Memory]) -> list[MemoryItem]:
    return [
        MemoryItem(
            id=str(row.id),
            kind=MemoryKind(row.kind).value,
            content=row.content,
            importance=row.importance,
            pinned=row.pinned,
        )
        for row in memories
    ]


__all__ = ["MAX_FOLD_PER_PASS", "MAX_MEMORY_CHARS", "SUMMARY_BUDGET_RATIO", "MemoryService"]
