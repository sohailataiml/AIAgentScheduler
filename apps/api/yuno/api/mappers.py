"""Database row to API contract mapping.

Kept in one place so a model column can never leak into a payload by accident.
"""

from __future__ import annotations

from yuno.api.schemas.agent import AgentRead
from yuno.api.schemas.channel import (
    ChannelConnectionRead,
    ChannelDeliveryRead,
    ChannelHealthRead,
    ChannelUpdateRead,
)
from yuno.api.schemas.governance import GuardrailDecisionRead, ScheduleOccurrenceRead
from yuno.api.schemas.memory import ConversationSummaryRead, MemoryRead
from yuno.api.schemas.messaging import DeadLetterRead, DeliveryRead, MessageRead
from yuno.api.schemas.run import (
    ChannelOutputRead,
    EventRead,
    RunDetail,
    RunEdgeRead,
    RunLoopRead,
    RunNodeRead,
    RunRead,
)
from yuno.api.schemas.schedule import ScheduleRead
from yuno.api.schemas.workflow import (
    WorkflowDetail,
    WorkflowRead,
    WorkflowVersionRead,
    WorkflowVersionSummary,
)
from yuno.db.models.agent import Agent, AgentSchedule
from yuno.db.models.channel import ChannelUpdate
from yuno.db.models.event import Event
from yuno.db.models.governance import (
    ConversationSummary,
    GuardrailDecisionRecord,
    ScheduleOccurrence,
)
from yuno.db.models.memory import Memory
from yuno.db.models.messaging import AgentMessage, DeadLetter, OutboxMessage
from yuno.db.models.run import RunNode, WorkflowRun
from yuno.db.models.workflow import (
    ChannelOutput,
    RunEdge,
    RunLoopCounter,
    Workflow,
    WorkflowVersion,
)
from yuno.domain.workflow import WorkflowDefinition
from yuno.services.agents import policies_of
from yuno.services.channels import ConnectionSummary
from yuno.services.workflows import definition_hash


def agent_to_read(agent: Agent) -> AgentRead:
    policies = policies_of(agent)
    return AgentRead(
        id=agent.id,
        workspace_id=agent.workspace_id,
        slug=agent.slug,
        name=agent.name,
        description=agent.description,
        status=agent.status,
        runtime_type=agent.runtime_type,
        persona=policies.persona,
        runtime=policies.runtime,
        tools=policies.tools,
        memory=policies.memory,
        guardrails=policies.guardrails,
        version=agent.version,
        created_at=agent.created_at,
        updated_at=agent.updated_at,
        archived_at=agent.archived_at,
    )


def schedule_to_read(schedule: AgentSchedule) -> ScheduleRead:
    return ScheduleRead(
        id=schedule.id,
        agent_id=schedule.agent_id,
        workflow_id=schedule.workflow_id,
        kind=schedule.kind,
        cron=schedule.cron,
        interval_seconds=schedule.interval_seconds,
        run_at=schedule.run_at,
        timezone=schedule.timezone,
        input_template=schedule.input_template_json,
        enabled=schedule.enabled,
        misfire_policy=schedule.misfire_policy,
        next_fire_at=schedule.next_fire_at,
        last_fire_at=schedule.last_fire_at,
        fire_count=schedule.fire_count,
        created_at=schedule.created_at,
        updated_at=schedule.updated_at,
    )


def memory_to_read(memory: Memory) -> MemoryRead:
    return MemoryRead(
        id=memory.id,
        agent_id=memory.agent_id,
        scope=memory.scope,
        scope_ref=memory.scope_ref,
        conversation_id=memory.conversation_id,
        kind=memory.kind,
        content=memory.content,
        importance=memory.importance,
        pinned=memory.pinned,
        source=memory.source,
        source_run_id=memory.source_run_id,
        source_node_id=memory.source_node_id,
        expires_at=memory.expires_at,
        created_at=memory.created_at,
    )


def node_to_read(node: RunNode) -> RunNodeRead:
    return RunNodeRead(
        id=node.id,
        run_id=node.run_id,
        agent_id=node.agent_id,
        node_key=node.node_key,
        node_type=node.node_type,
        iteration=node.iteration,
        status=node.status,
        input=node.input_json,
        output=node.output_json,
        attempt=node.attempt,
        max_attempts=node.max_attempts,
        available_at=node.available_at,
        queued_at=node.queued_at,
        started_at=node.started_at,
        finished_at=node.finished_at,
        error_code=node.error_code,
        error_message=node.error_message,
        input_tokens=node.input_tokens,
        output_tokens=node.output_tokens,
    )


def run_to_read(run: WorkflowRun) -> RunRead:
    return RunRead(
        id=run.id,
        workspace_id=run.workspace_id,
        agent_id=run.agent_id,
        workflow_version_id=run.workflow_version_id,
        trigger_type=run.trigger_type,
        trigger_ref=run.trigger_ref,
        status=run.status,
        input=run.input_json,
        output=run.output_json,
        correlation_id=run.correlation_id,
        retry_of_run_id=run.retry_of_run_id,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        cancel_requested_at=run.cancel_requested_at,
        error_code=run.error_code,
        error_message=run.error_message,
    )


def run_to_detail(
    run: WorkflowRun,
    nodes: list[RunNode],
    *,
    edges: list[RunEdge] | None = None,
    loops: list[RunLoopCounter] | None = None,
    outputs: list[ChannelOutput] | None = None,
    definition: WorkflowDefinition | None = None,
    workflow_version: int | None = None,
    workflow_slug: str | None = None,
) -> RunDetail:
    """A run with everything needed to render its graph overlay."""
    return RunDetail(
        **run_to_read(run).model_dump(by_alias=False),
        nodes=[node_to_read(node) for node in nodes],
        edges=[run_edge_to_read(edge) for edge in edges or []],
        loops=[run_loop_to_read(loop) for loop in loops or []],
        channel_outputs=[channel_output_to_read(output) for output in outputs or []],
        definition=definition,
        workflow_version=workflow_version,
        workflow_slug=workflow_slug,
    )


def run_edge_to_read(edge: RunEdge) -> RunEdgeRead:
    return RunEdgeRead(
        edge_id=edge.edge_id,
        source_key=edge.source_key,
        target_key=edge.target_key,
        source_iteration=edge.source_iteration,
        target_iteration=edge.target_iteration,
        resolution=edge.resolution,
        source_run_node_id=edge.source_run_node_id,
    )


def run_loop_to_read(loop: RunLoopCounter) -> RunLoopRead:
    return RunLoopRead(
        loop_key=loop.loop_key,
        iteration=loop.iteration,
        max_iterations=loop.max_iterations,
    )


def channel_output_to_read(output: ChannelOutput) -> ChannelOutputRead:
    return ChannelOutputRead(
        id=output.id,
        run_node_id=output.run_node_id,
        channel=output.channel,
        destination=output.destination,
        body=output.body,
        status=output.status,
        sent_at=output.sent_at,
        attempt=output.attempt,
        max_attempts=output.max_attempts,
        error_message=output.error_message,
        external_message_id=output.external_message_id,
        segments=output.segments,
        simulated=output.simulated,
    )


# --- channels -------------------------------------------------------------


def channel_connection_to_read(
    summary: ConnectionSummary, *, health: ChannelHealthRead | None = None
) -> ChannelConnectionRead:
    connection = summary.connection
    return ChannelConnectionRead(
        id=connection.id,
        channel=connection.channel,
        status=connection.status,
        mode=connection.mode,
        display_name=connection.display_name,
        external_id=connection.external_id,
        default_workflow_id=connection.default_workflow_id,
        default_workflow_slug=summary.workflow_slug,
        default_agent_id=connection.default_agent_id,
        allowed_chat_ids=[str(item) for item in connection.allowed_chat_ids],
        webhook_registered=connection.webhook_registered,
        webhook_url=connection.webhook_url,
        last_inbound_at=connection.last_inbound_at,
        last_outbound_at=connection.last_outbound_at,
        last_error=connection.last_error,
        created_at=connection.created_at,
        updated_at=connection.updated_at,
        health=health,
        pending_deliveries=summary.pending_deliveries,
        failed_deliveries=summary.failed_deliveries,
    )


def channel_update_to_read(record: ChannelUpdate) -> ChannelUpdateRead:
    return ChannelUpdateRead(
        id=record.id,
        channel=record.channel,
        external_update_id=record.external_update_id,
        chat_id=record.chat_id,
        sender=record.sender,
        kind=record.kind,
        command=record.command,
        status=record.status,
        reason=record.reason,
        attachments=len(record.attachments),
        text_chars=record.text_chars,
        run_id=record.run_id,
        received_at=record.received_at,
    )


def channel_output_to_delivery_read(output: ChannelOutput) -> ChannelDeliveryRead:
    return ChannelDeliveryRead(
        id=output.id,
        channel=output.channel,
        destination=output.destination,
        body=output.body,
        status=output.status,
        attempt=output.attempt,
        max_attempts=output.max_attempts,
        available_at=output.available_at,
        sent_at=output.sent_at,
        error_message=output.error_message,
        external_message_id=output.external_message_id,
        segments=output.segments,
        simulated=output.simulated,
        run_id=output.run_id,
        created_at=output.created_at,
    )


# --- workflows ------------------------------------------------------------


def workflow_version_to_read(version: WorkflowVersion) -> WorkflowVersionRead:
    return WorkflowVersionRead(
        id=version.id,
        workflow_id=version.workflow_id,
        version=version.version,
        status=version.status,
        definition=WorkflowDefinition.model_validate(version.definition_json),
        definition_hash=version.definition_hash,
        created_by=version.created_by,
        notes=version.notes,
        created_at=version.created_at,
    )


def workflow_version_to_summary(version: WorkflowVersion) -> WorkflowVersionSummary:
    return WorkflowVersionSummary(
        id=version.id,
        version=version.version,
        status=version.status,
        definition_hash=version.definition_hash,
        created_by=version.created_by,
        notes=version.notes,
        created_at=version.created_at,
    )


def workflow_to_read(workflow: Workflow, published: WorkflowVersion | None) -> WorkflowRead:
    draft = WorkflowDefinition.model_validate(workflow.draft_definition_json or {})
    unpublished = published is None or definition_hash(draft) != published.definition_hash
    return WorkflowRead(
        id=workflow.id,
        workspace_id=workflow.workspace_id,
        slug=workflow.slug,
        name=workflow.name,
        description=workflow.description,
        status=workflow.status,
        draft=draft,
        published_version_id=workflow.published_version_id,
        latest_version=workflow.latest_version,
        has_unpublished_changes=unpublished,
        version=workflow.version,
        created_at=workflow.created_at,
        updated_at=workflow.updated_at,
        archived_at=workflow.archived_at,
    )


def workflow_to_detail(
    workflow: Workflow,
    published: WorkflowVersion | None,
    versions: list[WorkflowVersion],
) -> WorkflowDetail:
    return WorkflowDetail(
        **workflow_to_read(workflow, published).model_dump(by_alias=False),
        published=workflow_version_to_read(published) if published else None,
        versions=[workflow_version_to_summary(version) for version in versions],
    )


def event_to_read(event: Event) -> EventRead:
    return EventRead(
        sequence=event.sequence,
        id=event.id,
        type=event.type,
        run_id=event.run_id,
        run_node_id=event.run_node_id,
        agent_id=event.agent_id,
        payload=event.payload_json,
        correlation_id=event.correlation_id,
        occurred_at=event.occurred_at,
    )


def message_to_read(message: AgentMessage, outbox: OutboxMessage | None = None) -> MessageRead:
    return MessageRead(
        id=message.id,
        workflow_run_id=message.workflow_run_id,
        from_agent_id=message.from_agent_id,
        to_agent_id=message.to_agent_id,
        message_type=message.message_type,
        subject=message.subject,
        payload=message.payload_json,
        status=message.status,
        dedupe_key=message.dedupe_key,
        correlation_id=message.correlation_id,
        delivery_attempts=message.delivery_attempts,
        last_error=message.last_error,
        delivered_at=message.delivered_at,
        delivered_run_id=message.delivered_run_id,
        created_at=message.created_at,
        delivery=delivery_to_read(outbox) if outbox is not None else None,
    )


def delivery_to_read(outbox: OutboxMessage) -> DeliveryRead:
    return DeliveryRead(
        status=outbox.status,
        attempt=outbox.attempt,
        max_attempts=outbox.max_attempts,
        available_at=outbox.available_at,
        last_error=outbox.last_error,
        delivered_at=outbox.delivered_at,
    )


def dead_letter_to_read(dead: DeadLetter) -> DeadLetterRead:
    return DeadLetterRead(
        id=dead.id,
        message_id=dead.message_id,
        reason=dead.reason,
        detail=dead.detail,
        payload_snapshot=dead.payload_snapshot,
        attempts=dead.attempts,
        failed_at=dead.failed_at,
        replayed_at=dead.replayed_at,
    )


def occurrence_to_read(occurrence: ScheduleOccurrence) -> ScheduleOccurrenceRead:
    return ScheduleOccurrenceRead(
        id=occurrence.id,
        schedule_id=occurrence.schedule_id,
        scheduled_for=occurrence.scheduled_for,
        status=occurrence.status,
        attempt=occurrence.attempt,
        run_id=occurrence.run_id,
        started_at=occurrence.started_at,
        error_message=occurrence.error_message,
        created_at=occurrence.created_at,
    )


def summary_to_read(summary: ConversationSummary) -> ConversationSummaryRead:
    return ConversationSummaryRead(
        id=summary.id,
        agent_id=summary.agent_id,
        conversation_id=summary.conversation_id,
        summary=summary.summary,
        message_count=summary.message_count,
        covered_through_sequence=summary.covered_through_sequence,
        last_summarised_at=summary.last_summarised_at,
        updated_at=summary.updated_at,
    )


def guardrail_to_read(record: GuardrailDecisionRecord) -> GuardrailDecisionRead:
    return GuardrailDecisionRead(
        id=record.id,
        agent_id=record.agent_id,
        run_id=record.run_id,
        run_node_id=record.run_node_id,
        stage=record.stage,
        decision=record.decision,
        rule=record.rule,
        reason=record.reason,
        subject=record.subject,
        match_count=record.match_count,
        content_hash=record.content_hash,
        policy_snapshot=record.policy_snapshot_json,
        correlation_id=record.correlation_id,
        created_at=record.created_at,
    )


__all__ = [
    "agent_to_read",
    "channel_connection_to_read",
    "channel_output_to_delivery_read",
    "channel_output_to_read",
    "channel_update_to_read",
    "dead_letter_to_read",
    "delivery_to_read",
    "event_to_read",
    "guardrail_to_read",
    "memory_to_read",
    "message_to_read",
    "node_to_read",
    "occurrence_to_read",
    "run_edge_to_read",
    "run_loop_to_read",
    "run_to_detail",
    "run_to_read",
    "schedule_to_read",
    "summary_to_read",
    "workflow_to_detail",
    "workflow_to_read",
    "workflow_version_to_read",
    "workflow_version_to_summary",
]
