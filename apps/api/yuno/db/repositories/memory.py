"""Memory repository.

Selection is bounded by item count and character budget, and prefers pinned,
important, recent memories in that order. Conversation threads are addressed by
`conversation_id`, and the rolling summary for a thread lives in
`conversation_summaries` so a long conversation costs a constant amount of
context rather than a growing one.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import Select, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.db.models.governance import ConversationSummary
from yuno.db.models.memory import Memory
from yuno.db.util import rows_affected
from yuno.domain.enums import MemoryKind, MemoryScope


class MemoryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, memory: Memory) -> Memory:
        self._session.add(memory)
        return memory

    async def get(self, workspace_id: uuid.UUID, memory_id: uuid.UUID) -> Memory | None:
        result = await self._session.execute(
            select(Memory).where(Memory.id == memory_id, Memory.workspace_id == workspace_id)
        )
        return result.scalar_one_or_none()

    async def delete(self, workspace_id: uuid.UUID, memory_id: uuid.UUID) -> bool:
        result = await self._session.execute(
            delete(Memory).where(Memory.id == memory_id, Memory.workspace_id == workspace_id)
        )
        return bool(rows_affected(result))

    async def list_for_agent(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        scope: MemoryScope | None = None,
        kind: MemoryKind | None = None,
        conversation_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[Memory], int]:
        base: Select[tuple[Memory]] = select(Memory).where(
            Memory.workspace_id == workspace_id, Memory.agent_id == agent_id
        )
        if scope is not None:
            base = base.where(Memory.scope == scope.value)
        if kind is not None:
            base = base.where(Memory.kind == kind.value)
        if conversation_id is not None:
            base = base.where(Memory.conversation_id == conversation_id)

        total = await self._session.execute(select(func.count()).select_from(base.subquery()))
        page = await self._session.execute(
            base.order_by(Memory.created_at.desc(), Memory.id.desc()).limit(limit).offset(offset)
        )
        return page.scalars().all(), int(total.scalar_one())

    async def select_for_turn(
        self,
        agent_id: uuid.UUID,
        *,
        scopes: Sequence[MemoryScope],
        scope_ref: str = "",
        conversation_id: str = "",
        max_items: int,
        max_chars: int,
        now: datetime | None = None,
    ) -> list[Memory]:
        """Bounded context selection.

        Ordering is pinned first, then importance, then recency. The character
        budget is applied after ordering so the most valuable memories survive
        truncation rather than whichever happened to be fetched first, and a
        pinned memory cannot be crowded out by chatter.

        Working memory is excluded here: it belongs to one conversation and is
        selected separately by `select_conversation_window`, so a long-running
        agent's scratch notes never displace its durable facts.
        """
        if max_items <= 0 or max_chars <= 0 or not scopes:
            return []

        moment = now or datetime.now(UTC)
        scope_values = [scope.value for scope in scopes]

        statement = (
            select(Memory)
            .where(
                Memory.agent_id == agent_id,
                Memory.scope.in_(scope_values),
                Memory.kind != MemoryKind.WORKING.value,
                or_(Memory.expires_at.is_(None), Memory.expires_at > moment),
                # An agent-scoped memory has no ref; narrower scopes must match.
                or_(Memory.scope_ref == "", Memory.scope_ref == scope_ref),
                # Likewise for threads: an untagged memory belongs to all of
                # them, a tagged one only to its own.
                or_(Memory.conversation_id == "", Memory.conversation_id == conversation_id),
            )
            .order_by(
                Memory.pinned.desc(),
                Memory.importance.desc(),
                Memory.created_at.desc(),
                Memory.id.desc(),
            )
            .limit(max_items)
        )
        result = await self._session.execute(statement)
        return _within_budget(result.scalars().all(), max_chars)

    async def select_conversation_window(
        self,
        agent_id: uuid.UUID,
        *,
        conversation_id: str,
        max_items: int,
        max_chars: int,
        now: datetime | None = None,
    ) -> list[Memory]:
        """The most recent working memory of one conversation, oldest first.

        Recency wins here rather than importance: working memory is what just
        happened, and reordering it would misrepresent the conversation.
        """
        if not conversation_id or max_items <= 0 or max_chars <= 0:
            return []

        moment = now or datetime.now(UTC)
        result = await self._session.execute(
            select(Memory)
            .where(
                Memory.agent_id == agent_id,
                Memory.conversation_id == conversation_id,
                Memory.kind == MemoryKind.WORKING.value,
                or_(Memory.expires_at.is_(None), Memory.expires_at > moment),
            )
            .order_by(Memory.created_at.desc(), Memory.id.desc())
            .limit(max_items)
        )
        newest_first = _within_budget(result.scalars().all(), max_chars)
        return list(reversed(newest_first))

    # --- conversation summaries -------------------------------------------

    async def get_summary(
        self, agent_id: uuid.UUID, conversation_id: str
    ) -> ConversationSummary | None:
        found: ConversationSummary | None = await self._session.scalar(
            select(ConversationSummary).where(
                ConversationSummary.agent_id == agent_id,
                ConversationSummary.conversation_id == conversation_id,
            )
        )
        return found

    async def list_summaries(
        self,
        workspace_id: uuid.UUID,
        *,
        agent_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[ConversationSummary], int]:
        base: Select[tuple[ConversationSummary]] = select(ConversationSummary).where(
            ConversationSummary.workspace_id == workspace_id
        )
        if agent_id is not None:
            base = base.where(ConversationSummary.agent_id == agent_id)

        total = await self._session.scalar(select(func.count()).select_from(base.subquery()))
        page = await self._session.scalars(
            base.order_by(ConversationSummary.updated_at.desc()).limit(limit).offset(offset)
        )
        return page.all(), int(total or 0)

    async def unsummarised_threads(
        self, *, minimum_entries: int, limit: int = 50
    ) -> Sequence[tuple[uuid.UUID, uuid.UUID, str, int]]:
        """Threads with enough working memory to be worth folding.

        Returns `(workspace_id, agent_id, conversation_id, entry_count)`. The
        threshold is applied in SQL so the summariser never loads a thread it is
        going to ignore.
        """
        result = await self._session.execute(
            select(
                Memory.workspace_id,
                Memory.agent_id,
                Memory.conversation_id,
                func.count().label("entries"),
            )
            .where(
                Memory.kind == MemoryKind.WORKING.value,
                Memory.conversation_id != "",
                Memory.pinned.is_(False),
            )
            .group_by(Memory.workspace_id, Memory.agent_id, Memory.conversation_id)
            .having(func.count() >= minimum_entries)
            .order_by(func.count().desc())
            .limit(limit)
        )
        return [(row[0], row[1], row[2], int(row[3])) for row in result.all()]

    async def thread_entries(
        self, agent_id: uuid.UUID, conversation_id: str, *, limit: int
    ) -> Sequence[Memory]:
        """The oldest working entries of a thread, in order."""
        result = await self._session.execute(
            select(Memory)
            .where(
                Memory.agent_id == agent_id,
                Memory.conversation_id == conversation_id,
                Memory.kind == MemoryKind.WORKING.value,
                Memory.pinned.is_(False),
            )
            .order_by(Memory.created_at, Memory.id)
            .limit(limit)
        )
        return result.scalars().all()

    async def delete_entries(self, memory_ids: Sequence[uuid.UUID]) -> int:
        """Remove entries that have been folded into a summary.

        Deleting is what makes the summary *rolling*: without it the thread
        would keep every entry and the retrieval budget would grow forever.
        """
        if not memory_ids:
            return 0
        result = await self._session.execute(delete(Memory).where(Memory.id.in_(memory_ids)))
        return rows_affected(result)


def _within_budget(memories: Sequence[Memory], max_chars: int) -> list[Memory]:
    """Take memories in the given order until the character budget runs out."""
    selected: list[Memory] = []
    used = 0
    for memory in memories:
        cost = len(memory.content)
        if used + cost > max_chars:
            continue
        selected.append(memory)
        used += cost
    return selected


__all__ = ["MemoryRepository"]
