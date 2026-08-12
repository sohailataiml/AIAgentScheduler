"""Workflow endpoints.

Draft editing is synchronous; starting a run is not. `POST /runs` returns 202
with a run reference and the SSE URL, and supports `Idempotency-Key` so a
retried request can never start a second run.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query, Response, status

from yuno.api.deps import CorrelationIdDep, SessionDep, SettingsDep, WorkspaceIdDep
from yuno.api.mappers import workflow_to_detail, workflow_to_read, workflow_version_to_read
from yuno.api.schemas.base import Page
from yuno.api.schemas.workflow import (
    PublishRequest,
    PublishResponse,
    RunAccepted,
    StartRunRequest,
    ValidateRequest,
    ValidationRead,
    WorkflowCreate,
    WorkflowDetail,
    WorkflowRead,
    WorkflowUpdate,
)
from yuno.core.errors import ConflictError, IdempotencyConflictError
from yuno.db.repositories.idempotency import IdempotencyRepository, hash_request
from yuno.domain.enums import TriggerType
from yuno.services.dispatch import SideEffects, flush
from yuno.services.workflows import WorkflowService

router = APIRouter(tags=["workflows"])

START_RUN_SCOPE = "start_workflow"


@router.get("/workflows", response_model=Page[WorkflowRead], summary="List workflows")
async def list_workflows(
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    include_archived: Annotated[bool, Query(alias="includeArchived")] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[WorkflowRead]:
    service = WorkflowService(session, workspace_id=workspace_id)
    workflows, total = await service.list(
        include_archived=include_archived, limit=limit, offset=offset
    )

    items = []
    for workflow in workflows:
        published = await service.published_version(workflow)
        items.append(workflow_to_read(workflow, published))
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.post(
    "/workflows",
    response_model=WorkflowDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Create a workflow",
)
async def create_workflow(
    payload: WorkflowCreate, session: SessionDep, workspace_id: WorkspaceIdDep
) -> WorkflowDetail:
    service = WorkflowService(session, workspace_id=workspace_id)
    workflow = await service.create(payload)
    await session.commit()
    return workflow_to_detail(workflow, None, [])


@router.get(
    "/workflows/{workflow_id}",
    response_model=WorkflowDetail,
    summary="Get a workflow with its draft and published version",
)
async def get_workflow(
    workflow_id: uuid.UUID, session: SessionDep, workspace_id: WorkspaceIdDep
) -> WorkflowDetail:
    service = WorkflowService(session, workspace_id=workspace_id)
    workflow = await service.get(workflow_id)
    published = await service.published_version(workflow)
    versions = await service.versions(workflow_id)
    return workflow_to_detail(workflow, published, list(versions))


@router.patch(
    "/workflows/{workflow_id}",
    response_model=WorkflowDetail,
    summary="Save the draft",
    description=(
        "Autosave target. Send the `version` you last read to detect a "
        "concurrent edit; a stale value returns 409 rather than overwriting."
    ),
)
async def update_workflow(
    workflow_id: uuid.UUID,
    payload: WorkflowUpdate,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
) -> WorkflowDetail:
    service = WorkflowService(session, workspace_id=workspace_id)
    workflow = await service.update(workflow_id, payload)
    published = await service.published_version(workflow)
    await session.commit()
    return workflow_to_detail(workflow, published, [])


@router.delete(
    "/workflows/{workflow_id}",
    response_model=WorkflowDetail,
    summary="Archive a workflow",
    description="Soft delete. Published versions and their runs stay inspectable.",
)
async def archive_workflow(
    workflow_id: uuid.UUID, session: SessionDep, workspace_id: WorkspaceIdDep
) -> WorkflowDetail:
    service = WorkflowService(session, workspace_id=workspace_id)
    workflow = await service.archive(workflow_id)
    published = await service.published_version(workflow)
    await session.commit()
    return workflow_to_detail(workflow, published, [])


@router.post(
    "/workflows/{workflow_id}/validate",
    response_model=ValidationRead,
    summary="Validate a graph",
    description=(
        "Checks the supplied definition, or the stored draft when none is sent. "
        "Every issue names the node or edge it concerns so the editor can "
        "highlight it. Always returns 200 - an invalid graph is an answer, not "
        "an error."
    ),
)
async def validate_workflow(
    workflow_id: uuid.UUID,
    payload: ValidateRequest,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
) -> ValidationRead:
    service = WorkflowService(session, workspace_id=workspace_id)
    _, report = await service.validate(workflow_id, payload.definition)
    return ValidationRead.model_validate(report.as_payload())


@router.post(
    "/workflows/{workflow_id}/publish",
    response_model=PublishResponse,
    summary="Publish an immutable version",
    description=(
        "Freezes the current draft. Rejected with 422 and the full validation "
        "report if the graph is invalid. Republishing an unchanged draft returns "
        "the version already in force."
    ),
)
async def publish_workflow(
    workflow_id: uuid.UUID,
    payload: PublishRequest,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
) -> PublishResponse:
    service = WorkflowService(session, workspace_id=workspace_id)
    before = await service.get(workflow_id)
    previous_version_id = before.published_version_id

    workflow, version = await service.publish(workflow_id, notes=payload.notes)
    await session.commit()

    return PublishResponse(
        workflow_id=workflow.id,
        version=workflow_version_to_read(version),
        created=version.id != previous_version_id,
    )


@router.post(
    "/workflows/{workflow_id}/runs",
    response_model=RunAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a run",
    description=(
        "Creates a durable run against the published version and queues its "
        "trigger node. Send an `Idempotency-Key` header to make a retried "
        "request safe."
    ),
)
async def start_workflow_run(
    workflow_id: uuid.UUID,
    payload: StartRunRequest,
    session: SessionDep,
    workspace_id: WorkspaceIdDep,
    correlation_id: CorrelationIdDep,
    settings: SettingsDep,
    response: Response,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> RunAccepted:
    idempotency = IdempotencyRepository(session)
    request_hash = hash_request(
        {"workflowId": str(workflow_id), **payload.model_dump(mode="json", by_alias=True)}
    )

    if idempotency_key:
        existing = await idempotency.get(workspace_id, START_RUN_SCOPE, idempotency_key)
        if existing is not None:
            if existing.request_hash != request_hash:
                raise IdempotencyConflictError(
                    "This Idempotency-Key was already used with a different request body.",
                    details={"idempotencyKey": idempotency_key},
                )
            response.status_code = existing.status_code
            return RunAccepted.model_validate(existing.response_json)

    effects = SideEffects()
    service = WorkflowService(session, workspace_id=workspace_id)
    started = await service.start_run(
        workflow_id,
        input_text=payload.input,
        context=payload.context,
        trigger_type=TriggerType.UI,
        correlation_id=correlation_id or None,
        effects=effects,
    )

    accepted = RunAccepted(
        run_id=started.run_id,
        workflow_id=started.workflow_id,
        workflow_version_id=started.workflow_version_id,
        version=started.version,
        status=started.status.value,
        correlation_id=started.correlation_id,
        events_url=f"{settings.api_public_url}/api/v1/events/stream?runId={started.run_id}",
    )

    if idempotency_key:
        claimed = await idempotency.claim(
            workspace_id=workspace_id,
            scope=START_RUN_SCOPE,
            key=idempotency_key,
            request_hash=request_hash,
            response=accepted.model_dump(mode="json", by_alias=True),
            status_code=status.HTTP_202_ACCEPTED,
        )
        if not claimed:
            # Another request won the race; roll back and return its answer
            # rather than starting a second run.
            await session.rollback()
            winner = await idempotency.get(workspace_id, START_RUN_SCOPE, idempotency_key)
            if winner is None:  # pragma: no cover - the row cannot vanish
                raise ConflictError("Concurrent request with the same Idempotency-Key.")
            if winner.request_hash != request_hash:
                raise IdempotencyConflictError(
                    "This Idempotency-Key was already used with a different request body.",
                    details={"idempotencyKey": idempotency_key},
                )
            return RunAccepted.model_validate(winner.response_json)

    # Commit first: the queue must never learn about work the database has not
    # durably recorded.
    await session.commit()
    await flush(effects)
    return accepted


__all__ = ["START_RUN_SCOPE", "router"]
