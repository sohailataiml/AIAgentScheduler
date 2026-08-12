"""Recording guardrail decisions.

The rules themselves live in `yuno.domain.guardrails` and stay pure. This
service is the thin layer that turns a verdict into a durable row plus an event,
so an operator can answer "why was that blocked?" from the database rather than
from logs that may have rotated.

Only non-allow verdicts are recorded. Writing a row for every permitted turn
would bury the handful that matter, and the run's own events already prove the
turn happened.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.core.ids import new_id
from yuno.db.models.governance import GuardrailDecisionRecord
from yuno.domain import event_types
from yuno.domain.enums import GuardrailDecision, GuardrailStage
from yuno.domain.guardrails import GuardrailVerdict
from yuno.domain.policies import GuardrailPolicy
from yuno.services.events import EventService


class GuardrailService:
    """Persists guardrail outcomes alongside the work that produced them."""

    def __init__(self, session: AsyncSession, *, workspace_id: uuid.UUID) -> None:
        self._session = session
        self._workspace_id = workspace_id

    def record(
        self,
        verdict: GuardrailVerdict,
        *,
        policy: GuardrailPolicy | None = None,
        agent_id: uuid.UUID | None = None,
        run_id: uuid.UUID | None = None,
        run_node_id: uuid.UUID | None = None,
        correlation_id: str = "",
        events: EventService | None = None,
    ) -> GuardrailDecisionRecord | None:
        """Record a verdict if it is noteworthy. Returns the row, or None.

        Called inside the caller's transaction so the decision commits with the
        state it applies to: a blocked output and its explanation are never
        separable.
        """
        if not verdict.is_noteworthy:
            return None

        record = GuardrailDecisionRecord(
            id=new_id(),
            workspace_id=self._workspace_id,
            agent_id=agent_id,
            run_id=run_id,
            run_node_id=run_node_id,
            stage=verdict.stage.value,
            decision=verdict.decision.value,
            rule=verdict.rule[:64],
            reason=verdict.reason,
            subject=verdict.subject[:64],
            match_count=verdict.match_count,
            content_hash=verdict.content_hash,
            policy_snapshot_json=policy.model_dump(mode="json") if policy else {},
            correlation_id=correlation_id[:64],
        )
        self._session.add(record)

        if events is not None:
            events.append(
                workspace_id=self._workspace_id,
                type=(
                    event_types.GUARDRAIL_REDACTED
                    if verdict.decision is GuardrailDecision.REDACT
                    else event_types.GUARDRAIL_BLOCKED
                ),
                payload={
                    "stage": verdict.stage.value,
                    "decision": verdict.decision.value,
                    "rule": verdict.rule,
                    "subject": verdict.subject,
                    "matchCount": verdict.match_count,
                    "reason": verdict.reason,
                },
                correlation_id=correlation_id,
                run_id=run_id,
                run_node_id=run_node_id,
                agent_id=agent_id,
            )
        return record

    async def list_decisions(
        self,
        *,
        agent_id: uuid.UUID | None = None,
        run_id: uuid.UUID | None = None,
        stage: GuardrailStage | None = None,
        decision: GuardrailDecision | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[GuardrailDecisionRecord], int]:
        base = select(GuardrailDecisionRecord).where(
            GuardrailDecisionRecord.workspace_id == self._workspace_id
        )
        base = self._filter(base, agent_id, run_id, stage, decision)

        total = await self._session.scalar(select(func.count()).select_from(base.subquery()))
        rows = await self._session.scalars(
            base.order_by(GuardrailDecisionRecord.created_at.desc()).limit(limit).offset(offset)
        )
        return list(rows), int(total or 0)

    @staticmethod
    def _filter(
        statement: Select[tuple[GuardrailDecisionRecord]],
        agent_id: uuid.UUID | None,
        run_id: uuid.UUID | None,
        stage: GuardrailStage | None,
        decision: GuardrailDecision | None,
    ) -> Select[tuple[GuardrailDecisionRecord]]:
        if agent_id is not None:
            statement = statement.where(GuardrailDecisionRecord.agent_id == agent_id)
        if run_id is not None:
            statement = statement.where(GuardrailDecisionRecord.run_id == run_id)
        if stage is not None:
            statement = statement.where(GuardrailDecisionRecord.stage == stage.value)
        if decision is not None:
            statement = statement.where(GuardrailDecisionRecord.decision == decision.value)
        return statement


__all__ = ["GuardrailService"]
