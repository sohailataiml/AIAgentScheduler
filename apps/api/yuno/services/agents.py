"""Agent application service.

Owns CRUD, policy validation, archiving, and the test-turn command. A test turn
is a real durable run with one agent node, so it exercises exactly the machinery
that workflow execution will use.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.api.schemas.agent import AgentCreate, AgentUpdate
from yuno.core.errors import ConflictError, NotFoundError, ValidationFailedError
from yuno.core.ids import new_correlation_id, new_id
from yuno.db.models.agent import Agent
from yuno.db.models.run import RunNode, WorkflowRun
from yuno.db.repositories.agent import AgentRepository
from yuno.db.repositories.run import RunRepository
from yuno.db.session import unit_of_work
from yuno.domain import event_types
from yuno.domain.enums import AgentStatus, NodeType, RunNodeStatus, RunStatus, TriggerType
from yuno.domain.guardrails import check_ingress
from yuno.domain.policies import (
    AgentPolicySnapshot,
    GuardrailPolicy,
    MemoryPolicy,
    PersonaConfig,
    RuntimeConfig,
    ToolPolicy,
)
from yuno.services.dispatch import SideEffects
from yuno.services.events import EventService
from yuno.services.guardrails import GuardrailService

TEST_TURN_NODE_KEY = "agent"


@dataclass(frozen=True)
class TestTurnStarted:
    run_id: uuid.UUID
    run_node_id: uuid.UUID
    agent_id: uuid.UUID
    correlation_id: str
    status: RunStatus


def policies_of(agent: Agent) -> AgentPolicySnapshot:
    """Rebuild the validated policy objects from an agent's stored JSON.

    Reading through the same models the API validates with means a policy that
    became invalid (for example after a rule was tightened) fails loudly here
    rather than silently mis-executing.
    """
    return AgentPolicySnapshot(
        persona=PersonaConfig(
            persona_prompt=agent.persona_prompt,
            model=agent.model,
            temperature=agent.temperature,
        ),
        runtime=RuntimeConfig.model_validate(agent.runtime_config_json or {}),
        tools=ToolPolicy.model_validate(agent.tool_allowlist_json or {}),
        memory=MemoryPolicy.model_validate(agent.memory_policy_json or {}),
        guardrails=GuardrailPolicy.model_validate(agent.guardrail_policy_json or {}),
    )


class AgentService:
    def __init__(self, session: AsyncSession, *, workspace_id: uuid.UUID) -> None:
        self._session = session
        self._workspace_id = workspace_id
        self._agents = AgentRepository(session)
        self._runs = RunRepository(session)
        self._events = EventService(session)

    @property
    def events(self) -> EventService:
        return self._events

    # --- queries ----------------------------------------------------------

    async def get(self, agent_id: uuid.UUID) -> Agent:
        agent = await self._agents.get(self._workspace_id, agent_id)
        if agent is None:
            raise NotFoundError("Agent not found.", details={"agentId": str(agent_id)})
        return agent

    async def list(
        self,
        *,
        status: AgentStatus | None = None,
        include_archived: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[Agent], int]:
        return await self._agents.list(
            self._workspace_id,
            status=status,
            include_archived=include_archived,
            limit=limit,
            offset=offset,
        )

    # --- commands ---------------------------------------------------------

    async def create(self, payload: AgentCreate) -> Agent:
        existing = await self._agents.get_by_slug(self._workspace_id, payload.slug)
        if existing is not None:
            raise ConflictError(
                f"An agent with slug '{payload.slug}' already exists.",
                details={"slug": payload.slug},
            )

        agent = Agent(
            id=new_id(),
            workspace_id=self._workspace_id,
            slug=payload.slug,
            name=payload.name,
            description=payload.description,
            status=payload.status.value,
            runtime_type=payload.runtime_type.value,
            runtime_config_json=payload.runtime.model_dump(mode="json"),
            persona_prompt=payload.persona.persona_prompt,
            model=payload.persona.model,
            temperature=payload.persona.temperature,
            tool_allowlist_json=payload.tools.model_dump(mode="json"),
            memory_policy_json=payload.memory.model_dump(mode="json"),
            guardrail_policy_json=payload.guardrails.model_dump(mode="json"),
            version=1,
        )
        self._agents.add(agent)

        try:
            await self._session.flush()
        except IntegrityError as exc:  # concurrent create with the same slug
            raise ConflictError(
                f"An agent with slug '{payload.slug}' already exists.",
                details={"slug": payload.slug},
            ) from exc
        return agent

    async def update(self, agent_id: uuid.UUID, payload: AgentUpdate) -> Agent:
        agent = await self.get(agent_id)

        if payload.version is not None and payload.version != agent.version:
            raise ConflictError(
                "This agent was modified by someone else. Reload and reapply your changes.",
                details={"expectedVersion": payload.version, "currentVersion": agent.version},
            )
        if agent.status == AgentStatus.ARCHIVED.value:
            raise ConflictError(
                "An archived agent cannot be edited.", details={"status": "archived"}
            )

        if payload.name is not None:
            agent.name = payload.name
        if payload.description is not None:
            agent.description = payload.description
        if payload.status is not None:
            if payload.status is AgentStatus.ARCHIVED:
                raise ValidationFailedError(
                    "Use DELETE to archive an agent.", details={"status": "archived"}
                )
            agent.status = payload.status.value
        if payload.persona is not None:
            agent.persona_prompt = payload.persona.persona_prompt
            agent.model = payload.persona.model
            agent.temperature = payload.persona.temperature
        if payload.runtime is not None:
            agent.runtime_config_json = payload.runtime.model_dump(mode="json")
        if payload.tools is not None:
            agent.tool_allowlist_json = payload.tools.model_dump(mode="json")
        if payload.memory is not None:
            agent.memory_policy_json = payload.memory.model_dump(mode="json")
        if payload.guardrails is not None:
            agent.guardrail_policy_json = payload.guardrails.model_dump(mode="json")

        agent.version += 1
        await self._session.flush()
        return agent

    async def archive(self, agent_id: uuid.UUID) -> Agent:
        """Soft delete. History, runs, and memories stay inspectable."""
        agent = await self.get(agent_id)
        if agent.status == AgentStatus.ARCHIVED.value:
            return agent

        agent.status = AgentStatus.ARCHIVED.value
        agent.archived_at = datetime.now(UTC)
        agent.version += 1
        await self._session.flush()
        return agent

    async def start_test_turn(
        self,
        agent_id: uuid.UUID,
        *,
        input_text: str,
        context: dict[str, str] | None = None,
        correlation_id: str | None = None,
        trigger_type: TriggerType = TriggerType.AGENT_TEST,
        trigger_ref: str = "",
        effects: SideEffects,
    ) -> TestTurnStarted:
        """Persist a run plus its single node, then ask for it to be enqueued.

        Nothing here talks to Redis or the runtime: the caller flushes side
        effects after the transaction commits, so a crash between commit and
        enqueue leaves a `queued` row the recovery sweep will pick up.
        """
        agent = await self.get(agent_id)
        if agent.status != AgentStatus.ACTIVE.value:
            raise ConflictError(
                "Only an active agent can run a test turn.",
                details={"status": agent.status},
            )

        policies = policies_of(agent)
        guardrails = policies.guardrails
        # The ingress checkpoint: untrusted input is bounded before it is
        # stored, so an oversized submission never becomes an oversized row.
        ingress = check_ingress(input_text, guardrails)
        if not ingress.allowed:
            # Deliberately its own transaction. Rejecting the request rolls the
            # caller's transaction back, and an audit record that vanishes with
            # the thing it was auditing is worse than none at all.
            async with unit_of_work() as audit:
                GuardrailService(audit, workspace_id=self._workspace_id).record(
                    ingress,
                    policy=guardrails,
                    agent_id=agent.id,
                    correlation_id=correlation_id or "",
                )
            raise ValidationFailedError(
                "Input exceeds this agent's configured maximum length.",
                details={
                    "maxInputChars": guardrails.max_input_chars,
                    "actualChars": len(input_text),
                },
            )

        correlation = correlation_id or new_correlation_id()
        now = datetime.now(UTC)
        deadline = now + timedelta(seconds=policies.runtime.timeout_seconds)

        run_input: dict[str, Any] = {"input": input_text, "context": dict(context or {})}
        run = WorkflowRun(
            id=new_id(),
            workspace_id=self._workspace_id,
            workflow_version_id=None,
            agent_id=agent.id,
            trigger_type=trigger_type.value,
            trigger_ref=trigger_ref or f"agent:{agent.slug}",
            input_json=run_input,
            status=RunStatus.PENDING.value,
            correlation_id=correlation,
            deadline_at=deadline,
        )
        self._runs.add_run(run)
        # Flush the run before its children. `run_nodes.run_id` and
        # `events.run_id` are real foreign keys, and SQLAlchemy's unit of work
        # only orders inserts across mappers that are linked by a relationship -
        # a column-level FK alone is not enough.
        await self._session.flush()

        node = RunNode(
            id=new_id(),
            workspace_id=self._workspace_id,
            run_id=run.id,
            agent_id=agent.id,
            node_key=TEST_TURN_NODE_KEY,
            node_type=NodeType.AGENT.value,
            iteration=0,
            status=RunNodeStatus.QUEUED.value,
            input_json=run_input,
            policy_snapshot_json=policies.model_dump(mode="json"),
            max_attempts=policies.runtime.max_attempts,
            queued_at=now,
            execution_id=new_id(),
        )
        self._runs.add_node(node)

        self._events.append(
            workspace_id=self._workspace_id,
            type=event_types.RUN_CREATED,
            payload={
                "runId": str(run.id),
                "agentSlug": agent.slug,
                "triggerType": trigger_type.value,
                "inputChars": len(input_text),
            },
            correlation_id=correlation,
            run_id=run.id,
            agent_id=agent.id,
        )
        self._events.append(
            workspace_id=self._workspace_id,
            type=event_types.NODE_QUEUED,
            payload={
                "runId": str(run.id),
                "runNodeId": str(node.id),
                "nodeKey": node.node_key,
                "nodeType": node.node_type,
                "iteration": node.iteration,
            },
            correlation_id=correlation,
            run_id=run.id,
            run_node_id=node.id,
            agent_id=agent.id,
        )

        await self._session.flush()

        effects.enqueue_node(node.id)
        effects.notifications.merge(self._events.pending)

        return TestTurnStarted(
            run_id=run.id,
            run_node_id=node.id,
            agent_id=agent.id,
            correlation_id=correlation,
            status=RunStatus.PENDING,
        )


__all__ = ["TEST_TURN_NODE_KEY", "AgentService", "TestTurnStarted", "policies_of"]
