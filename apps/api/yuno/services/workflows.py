"""Workflow application service.

Owns the lifecycle: create, edit a draft, validate, publish an immutable
version, start a run from that version, cancel, and retry.

Two invariants shape everything here:

* A draft may be incomplete or invalid; only a definition that passes
  `validate_definition` can become a version.
* A published version is never mutated. Editing the draft afterwards produces a
  new version, so a run started yesterday still describes exactly what ran.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.api.schemas.workflow import WorkflowCreate, WorkflowUpdate
from yuno.core.errors import ConflictError, NotFoundError, ValidationFailedError
from yuno.core.ids import new_correlation_id, new_id
from yuno.db.models.agent import Agent
from yuno.db.models.run import WorkflowRun
from yuno.db.models.workflow import Workflow, WorkflowVersion
from yuno.db.repositories.agent import AgentRepository
from yuno.db.repositories.run import RunRepository
from yuno.db.repositories.workflow import (
    RunGraphRepository,
    WorkflowRepository,
    WorkflowVersionRepository,
)
from yuno.domain import event_types
from yuno.domain.enums import AgentStatus, RunStatus, TriggerType, WorkflowStatus
from yuno.domain.workflow import WorkflowDefinition
from yuno.domain.workflow_validation import (
    AgentLookup,
    ValidationReport,
    validate_definition,
)
from yuno.services.dispatch import SideEffects
from yuno.services.events import EventService
from yuno.services.graph import TRIGGER_ROOT_ITERATION, GraphNavigator

MAX_TRIGGER_INPUT_CHARS = 32_000


@dataclass(frozen=True)
class RunStarted:
    run_id: uuid.UUID
    workflow_id: uuid.UUID
    workflow_version_id: uuid.UUID
    version: int
    correlation_id: str
    status: RunStatus


def definition_hash(definition: WorkflowDefinition) -> str:
    """Digest of the semantic content, so an unchanged republish is detectable."""
    canonical = json.dumps(
        definition.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class WorkflowService:
    def __init__(self, session: AsyncSession, *, workspace_id: uuid.UUID) -> None:
        self._session = session
        self._workspace_id = workspace_id
        self._workflows = WorkflowRepository(session)
        self._versions = WorkflowVersionRepository(session)
        self._runs = RunRepository(session)
        self._graph = RunGraphRepository(session)
        self._agents = AgentRepository(session)
        self._events = EventService(session)

    # --- queries ----------------------------------------------------------

    async def get(self, workflow_id: uuid.UUID) -> Workflow:
        workflow = await self._workflows.get(self._workspace_id, workflow_id)
        if workflow is None:
            raise NotFoundError("Workflow not found.", details={"workflowId": str(workflow_id)})
        return workflow

    async def list(
        self, *, include_archived: bool = False, limit: int = 50, offset: int = 0
    ) -> tuple[Sequence[Workflow], int]:
        return await self._workflows.list(
            self._workspace_id, include_archived=include_archived, limit=limit, offset=offset
        )

    async def versions(self, workflow_id: uuid.UUID) -> Sequence[WorkflowVersion]:
        await self.get(workflow_id)
        return await self._versions.list_for_workflow(workflow_id)

    async def published_version(self, workflow: Workflow) -> WorkflowVersion | None:
        if workflow.published_version_id is None:
            return None
        return await self._versions.get(self._workspace_id, workflow.published_version_id)

    # --- draft editing ----------------------------------------------------

    async def create(self, payload: WorkflowCreate) -> Workflow:
        if await self._workflows.get_by_slug(self._workspace_id, payload.slug) is not None:
            raise ConflictError(
                f"A workflow with slug '{payload.slug}' already exists.",
                details={"slug": payload.slug},
            )

        workflow = Workflow(
            id=new_id(),
            workspace_id=self._workspace_id,
            slug=payload.slug,
            name=payload.name,
            description=payload.description,
            status=WorkflowStatus.ACTIVE.value,
            draft_definition_json=payload.definition.model_dump(mode="json"),
            version=1,
        )
        self._workflows.add(workflow)
        try:
            await self._session.flush()
        except IntegrityError as exc:  # concurrent create with the same slug
            raise ConflictError(
                f"A workflow with slug '{payload.slug}' already exists.",
                details={"slug": payload.slug},
            ) from exc
        return workflow

    async def update(self, workflow_id: uuid.UUID, payload: WorkflowUpdate) -> Workflow:
        """Save the draft. Autosave sends this on every meaningful edit."""
        workflow = await self.get(workflow_id)

        if payload.version is not None and payload.version != workflow.version:
            raise ConflictError(
                "This workflow was modified elsewhere. Reload before saving again.",
                details={
                    "expectedVersion": payload.version,
                    "currentVersion": workflow.version,
                },
            )
        if workflow.status == WorkflowStatus.ARCHIVED.value:
            raise ConflictError(
                "An archived workflow cannot be edited.", details={"status": "archived"}
            )

        if payload.name is not None:
            workflow.name = payload.name
        if payload.description is not None:
            workflow.description = payload.description
        if payload.definition is not None:
            workflow.draft_definition_json = payload.definition.model_dump(mode="json")

        workflow.version += 1
        await self._session.flush()
        return workflow

    async def archive(self, workflow_id: uuid.UUID) -> Workflow:
        workflow = await self.get(workflow_id)
        if workflow.status == WorkflowStatus.ARCHIVED.value:
            return workflow

        workflow.status = WorkflowStatus.ARCHIVED.value
        workflow.archived_at = datetime.now(UTC)
        workflow.version += 1
        await self._session.flush()
        return workflow

    # --- validation and publish -------------------------------------------

    async def agent_lookup(self) -> AgentLookup:
        """Snapshot of which agents exist and may run, for graph validation."""
        agents, _ = await self._agents.list(self._workspace_id, include_archived=True, limit=500)
        return AgentLookup(
            active_ids={
                str(agent.id) for agent in agents if agent.status == AgentStatus.ACTIVE.value
            },
            known_ids={str(agent.id) for agent in agents},
        )

    async def validate(
        self, workflow_id: uuid.UUID, definition: WorkflowDefinition | None = None
    ) -> tuple[Workflow, ValidationReport]:
        """Validate the draft, or a candidate definition supplied by the editor."""
        workflow = await self.get(workflow_id)
        candidate = definition or self._draft_of(workflow)
        report = validate_definition(candidate, agents=await self.agent_lookup())
        return workflow, report

    async def publish(
        self, workflow_id: uuid.UUID, *, notes: str = "", created_by: str = "local-admin"
    ) -> tuple[Workflow, WorkflowVersion]:
        """Freeze the current draft into a new immutable version."""
        workflow = await self.get(workflow_id)
        if workflow.status == WorkflowStatus.ARCHIVED.value:
            raise ConflictError("An archived workflow cannot be published.")

        definition = self._draft_of(workflow)
        report = validate_definition(definition, agents=await self.agent_lookup())
        if not report.is_valid:
            raise ValidationFailedError(
                "This workflow cannot be published until its errors are fixed.",
                details=report.as_payload(),
            )

        digest = definition_hash(definition)
        current = await self.published_version(workflow)
        if current is not None and current.definition_hash == digest:
            # Nothing changed; hand back the version already in force rather
            # than minting an identical one.
            return workflow, current

        version = WorkflowVersion(
            id=new_id(),
            workspace_id=self._workspace_id,
            workflow_id=workflow.id,
            version=await self._versions.next_version_number(workflow.id),
            definition_json=definition.model_dump(mode="json"),
            created_by=created_by,
            notes=notes,
            definition_hash=digest,
        )
        self._versions.add(version)
        await self._session.flush()

        workflow.published_version_id = version.id
        workflow.latest_version = version.version
        workflow.version += 1
        await self._session.flush()

        return workflow, version

    # --- runs -------------------------------------------------------------

    async def start_run(
        self,
        workflow_id: uuid.UUID,
        *,
        input_text: str,
        context: dict[str, Any] | None = None,
        trigger_type: TriggerType = TriggerType.UI,
        trigger_ref: str = "",
        correlation_id: str | None = None,
        effects: SideEffects,
        retry_of_run_id: uuid.UUID | None = None,
    ) -> RunStarted:
        """Create a durable run from the published version and queue its trigger.

        Only the trigger node is created here. Every downstream node execution is
        created by the executor as the graph advances, which is what keeps
        conditional branches, merges, and bounded loops honest.
        """
        workflow = await self.get(workflow_id)
        version = await self.published_version(workflow)
        if version is None:
            raise ConflictError(
                "This workflow has no published version to run.",
                details={"workflowId": str(workflow_id)},
            )
        if len(input_text) > MAX_TRIGGER_INPUT_CHARS:
            raise ValidationFailedError(
                "The trigger input is too large.",
                details={"maxChars": MAX_TRIGGER_INPUT_CHARS, "actualChars": len(input_text)},
            )

        definition = WorkflowDefinition.model_validate(version.definition_json)
        trigger = definition.trigger
        if trigger is None:  # pragma: no cover - publish validation guarantees one
            raise ValidationFailedError("The published version has no trigger node.")

        correlation = correlation_id or new_correlation_id()
        now = datetime.now(UTC)
        run_input: dict[str, Any] = {"input": input_text, "context": dict(context or {})}

        run = WorkflowRun(
            id=new_id(),
            workspace_id=self._workspace_id,
            workflow_id=workflow.id,
            workflow_version_id=version.id,
            agent_id=None,
            trigger_type=trigger_type.value,
            trigger_ref=trigger_ref or f"workflow:{workflow.slug}",
            input_json=run_input,
            status=RunStatus.PENDING.value,
            correlation_id=correlation,
            deadline_at=now + timedelta(seconds=definition.limits.max_run_seconds),
            max_node_executions=definition.limits.max_node_executions,
            retry_of_run_id=retry_of_run_id,
        )
        self._runs.add_run(run)
        # Flush before the children: `run_nodes.run_id` and `events.run_id` are
        # real foreign keys and the ORM does not order inserts across mappers.
        await self._session.flush()

        navigator = GraphNavigator(definition)
        node = await navigator.create_node_execution(
            self._graph,
            workspace_id=self._workspace_id,
            run_id=run.id,
            node_key=trigger.id,
            iteration=TRIGGER_ROOT_ITERATION,
            node_input=run_input,
            agent_lookup={},
        )
        if node is None:  # pragma: no cover - a fresh run cannot already have one
            raise ConflictError("The trigger node already exists for this run.")

        self._events.append(
            workspace_id=self._workspace_id,
            type=event_types.RUN_CREATED,
            payload={
                "runId": str(run.id),
                "workflowId": str(workflow.id),
                "workflowSlug": workflow.slug,
                "workflowVersion": version.version,
                "triggerType": trigger_type.value,
                "inputChars": len(input_text),
            },
            correlation_id=correlation,
            run_id=run.id,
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
        )
        await self._session.flush()

        effects.enqueue_node(node.id)
        effects.notifications.merge(self._events.pending)

        return RunStarted(
            run_id=run.id,
            workflow_id=workflow.id,
            workflow_version_id=version.id,
            version=version.version,
            correlation_id=correlation,
            status=RunStatus.PENDING,
        )

    async def retry_run(self, run_id: uuid.UUID, *, effects: SideEffects) -> RunStarted:
        """Start a fresh run from the same input, linked to the original.

        A finished run is immutable history: retrying creates a new run rather
        than resurrecting one, so the failed attempt stays inspectable.
        """
        original = await self._runs.get_run(self._workspace_id, run_id)
        if original is None:
            raise NotFoundError("Run not found.", details={"runId": str(run_id)})
        if not RunStatus(original.status).is_terminal:
            raise ConflictError(
                "Only a finished run can be retried.",
                details={"status": original.status},
            )
        if original.workflow_id is None:
            raise ConflictError(
                "Only a workflow run can be retried. Start a new agent test turn instead.",
                details={"runId": str(run_id)},
            )

        run_input = original.input_json or {}
        return await self.start_run(
            original.workflow_id,
            input_text=str(run_input.get("input", "")),
            context=dict(run_input.get("context", {})),
            trigger_type=TriggerType(original.trigger_type),
            trigger_ref=original.trigger_ref,
            effects=effects,
            retry_of_run_id=original.id,
        )

    # --- helpers ----------------------------------------------------------

    def _draft_of(self, workflow: Workflow) -> WorkflowDefinition:
        try:
            return WorkflowDefinition.model_validate(workflow.draft_definition_json or {})
        except Exception as exc:
            raise ValidationFailedError(
                "The stored draft is not a valid workflow definition.",
                details={"reason": type(exc).__name__},
            ) from exc

    @property
    def events(self) -> EventService:
        return self._events


async def agents_by_id(session: AsyncSession, workspace_id: uuid.UUID) -> dict[str, Agent]:
    """Every agent in the workspace, keyed by string id, for node preparation."""
    agents, _ = await AgentRepository(session).list(workspace_id, include_archived=True, limit=500)
    return {str(agent.id): agent for agent in agents}


__all__ = [
    "MAX_TRIGGER_INPUT_CHARS",
    "RunStarted",
    "WorkflowService",
    "agents_by_id",
    "definition_hash",
]
