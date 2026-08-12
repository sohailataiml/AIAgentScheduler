"""Node execution.

This is the worker-side half of the control plane and the place where
at-least-once delivery is turned into idempotent effects.

Shape of one execution:

1. **Claim** (transaction) - conditional UPDATE on `(status, lease)`. If it
   matches no rows the node is terminal, already claimed, or still backing off,
   and the job returns without doing anything. This is what makes a duplicate
   delivery a no-op.
2. **Run** - agent nodes stream from the runtime adapter with no transaction
   open; every other node type is a pure function over its durable input.
3. **Settle** (transaction) - commit output, memory writes, the terminal event,
   *and the graph advancement* together. The UPDATE names the lease token, so a
   worker that lost its lease cannot commit late.

Committing the output and the downstream readiness decision in one transaction
is what makes a crash between them impossible: either the node succeeded and its
successors exist, or neither happened.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yuno.core.config import Settings
from yuno.core.errors import RuntimeProtocolError
from yuno.core.logging import get_logger, log_context
from yuno.db.models.agent import Agent
from yuno.db.models.run import RunNode, WorkflowRun
from yuno.db.repositories.run import RunRepository
from yuno.db.repositories.workflow import RunGraphRepository, WorkflowVersionRepository
from yuno.db.session import unit_of_work
from yuno.domain import event_types
from yuno.domain.backoff import next_attempt_at
from yuno.domain.enums import (
    GuardrailDecision,
    GuardrailStage,
    NodeType,
    RunNodeStatus,
    RunStatus,
)
from yuno.domain.guardrails import GuardrailVerdict, check_egress
from yuno.domain.policies import AgentPolicySnapshot
from yuno.domain.state_machines import derive_run_status
from yuno.domain.workflow import WorkflowDefinition
from yuno.observability.metrics import (
    RUN_NODE_DURATION,
    RUN_NODE_OUTCOMES,
    RUNTIME_TOKENS,
)
from yuno.services.agent_turn import AgentTurnRunner
from yuno.services.dispatch import SideEffects, flush
from yuno.services.events import EventService, notify
from yuno.services.graph import (
    AdvanceResult,
    GraphNavigator,
    LoopExhaustedError,
    NodeBudgetExhaustedError,
)
from yuno.services.guardrails import GuardrailService
from yuno.services.memories import MemoryService
from yuno.services.messages import MessageService
from yuno.services.nodes import PURE_NODE_TYPES, NodeOutcome, run_pure_node

logger = get_logger("yuno.execution")

HEARTBEAT_RATIO = 0.4


def _conversation_of(run: WorkflowRun) -> str:
    """The thread a run belongs to, from its own durable input.

    Carried in the run input rather than a column so a workflow run, an agent
    test turn, and a delivered message all say it the same way, and a run
    remains explainable from the row alone.
    """
    context = (run.input_json or {}).get("context") or {}
    if not isinstance(context, dict):
        return ""
    return str(context.get("conversationId", ""))[:120]


@dataclass(frozen=True)
class ClaimedNode:
    """Everything the node needs, detached from the claim transaction."""

    node_id: uuid.UUID
    run_id: uuid.UUID
    workspace_id: uuid.UUID
    agent_id: uuid.UUID
    execution_id: uuid.UUID
    node_key: str
    node_type: NodeType
    iteration: int
    attempt: int
    max_attempts: int
    lease_token: uuid.UUID
    node_input: dict[str, Any]
    run_input: dict[str, Any]
    policies: AgentPolicySnapshot | None
    input_template: str
    on_failure: str
    agent_slug: str
    agent_name: str
    correlation_id: str
    deadline_at: datetime
    definition: WorkflowDefinition | None
    workflow_id: uuid.UUID | None = None
    conversation_id: str = ""
    """The thread this turn belongs to. Empty means it is not part of one."""

    @property
    def is_agent_node(self) -> bool:
        return self.node_type is NodeType.AGENT


class LeaseLostError(Exception):
    """The node's lease expired or was taken; this worker must not commit."""


class ExecutionService:
    """Executes a single run node end to end and advances the graph."""

    def __init__(self, settings: Settings, runtime: Any) -> None:
        self._settings = settings
        self._runtime = runtime
        self._turns = AgentTurnRunner(runtime)
        self._lease_seconds = settings.node_lease_seconds

    async def execute(self, run_node_id: uuid.UUID) -> str:
        """Run one node. Returns a short outcome string for logs and tests."""
        claimed = await self._claim(run_node_id)
        if claimed is None:
            logger.info("node.claim_skipped", run_node_id=str(run_node_id))
            return "skipped"

        with log_context(
            correlation_id=claimed.correlation_id,
            run_id=str(claimed.run_id),
            run_node_id=str(claimed.node_id),
            agent_id=str(claimed.agent_id) if claimed.is_agent_node else None,
        ):
            started = time.perf_counter()
            try:
                outcome = await self._run_node(claimed)
            except LeaseLostError:
                logger.warning("node.lease_lost")
                RUN_NODE_OUTCOMES.labels(claimed.node_type.value, "lease_lost").inc()
                return "lease_lost"

            duration = time.perf_counter() - started
            if outcome.failure is not None:
                result = await self._settle_failure(claimed, outcome)
            else:
                result = await self._settle_success(claimed, outcome)

            RUN_NODE_DURATION.labels(claimed.node_type.value, result).observe(duration)
            RUN_NODE_OUTCOMES.labels(claimed.node_type.value, result).inc()
            return result

    # --- step 1: claim ----------------------------------------------------

    async def _claim(self, run_node_id: uuid.UUID) -> ClaimedNode | None:
        lease_token = uuid.uuid4()

        async with unit_of_work() as session:
            runs = RunRepository(session)
            node = await runs.claim(
                run_node_id, lease_token=lease_token, lease_seconds=self._lease_seconds
            )
            if node is None:
                return None

            run = await session.get(WorkflowRun, node.run_id)
            if run is None:  # pragma: no cover - FK guarantees this
                raise RuntimeProtocolError("run node references a missing run")

            if run.cancel_requested_at is not None:
                await runs.fail(
                    node.id,
                    lease_token=lease_token,
                    status=RunNodeStatus.CANCELLED,
                    error_code="run_cancelled",
                    error_message="The run was cancelled before this node started.",
                )
                return None

            if run.deadline_at is not None and run.deadline_at <= datetime.now(UTC):
                await runs.fail(
                    node.id,
                    lease_token=lease_token,
                    status=RunNodeStatus.TIMED_OUT,
                    error_code="run_deadline_exceeded",
                    error_message="The run passed its maxRunSeconds deadline.",
                )
                return None

            agent = await self._load_agent(session, node.agent_id)
            definition = await self._load_definition(session, run)

            events = EventService(session)
            events.append(
                workspace_id=node.workspace_id,
                type=event_types.NODE_STARTED,
                payload={
                    "runNodeId": str(node.id),
                    "nodeKey": node.node_key,
                    "nodeType": node.node_type,
                    "iteration": node.iteration,
                    "attempt": node.attempt,
                    "maxAttempts": node.max_attempts,
                },
                correlation_id=run.correlation_id,
                run_id=run.id,
                run_node_id=node.id,
                agent_id=node.agent_id,
            )
            if run.status == RunStatus.PENDING.value:
                await runs.set_run_status(
                    run.id, expected=[RunStatus.PENDING], new_status=RunStatus.RUNNING
                )
                events.append(
                    workspace_id=node.workspace_id,
                    type=event_types.RUN_STARTED,
                    payload={"runId": str(run.id)},
                    correlation_id=run.correlation_id,
                    run_id=run.id,
                )

            claimed = self._to_claimed(node, run, agent, definition, lease_token)
            pending = events.pending

        await notify(pending)
        return claimed

    @staticmethod
    async def _load_agent(session: AsyncSession, agent_id: uuid.UUID | None) -> Agent | None:
        if agent_id is None:
            return None
        result = await session.execute(select(Agent).where(Agent.id == agent_id))
        return result.scalar_one_or_none()

    @staticmethod
    async def _load_definition(
        session: AsyncSession, run: WorkflowRun
    ) -> WorkflowDefinition | None:
        """The immutable graph this run executes, or `None` for a test turn."""
        if run.workflow_version_id is None:
            return None
        version = await WorkflowVersionRepository(session).get_unscoped(run.workflow_version_id)
        if version is None:  # pragma: no cover - the FK restricts deletion
            return None
        return WorkflowDefinition.model_validate(version.definition_json)

    def _to_claimed(
        self,
        node: RunNode,
        run: WorkflowRun,
        agent: Agent | None,
        definition: WorkflowDefinition | None,
        lease_token: uuid.UUID,
    ) -> ClaimedNode:
        snapshot = node.policy_snapshot_json or {}
        policies = AgentPolicySnapshot.model_validate(snapshot) if snapshot.get("persona") else None
        # Node-level overrides live on the snapshot, so an agent test turn
        # (which has none) and a workflow node share one code path.
        overrides = policies.node if policies else None

        return ClaimedNode(
            node_id=node.id,
            run_id=node.run_id,
            workspace_id=node.workspace_id,
            agent_id=node.agent_id or uuid.UUID(int=0),
            execution_id=node.execution_id,
            node_key=node.node_key,
            node_type=NodeType(node.node_type),
            iteration=node.iteration,
            attempt=node.attempt,
            max_attempts=node.max_attempts,
            lease_token=lease_token,
            node_input=node.input_json or {},
            run_input=run.input_json or {},
            policies=policies,
            input_template=overrides.input_template if overrides else "",
            on_failure=overrides.on_failure if overrides else "fail_run",
            agent_slug=agent.slug if agent else "unknown",
            agent_name=agent.name if agent else "Unknown agent",
            correlation_id=run.correlation_id,
            deadline_at=run.deadline_at or datetime.now(UTC),
            definition=definition,
            workflow_id=run.workflow_id,
            conversation_id=_conversation_of(run),
        )

    # --- step 2: run ------------------------------------------------------

    async def _run_node(self, claimed: ClaimedNode) -> NodeOutcome:
        """Dispatch by node type. Only the agent node reaches the runtime."""
        if claimed.node_type in PURE_NODE_TYPES:
            return run_pure_node(
                claimed.node_type, claimed.node_key, claimed.node_input, claimed.definition
            )

        async def heartbeat(last: float) -> float:
            return await self._maybe_heartbeat(claimed, last)

        return await self._turns.run(claimed, heartbeat=heartbeat)

    async def _maybe_heartbeat(self, claimed: ClaimedNode, last: float) -> float:
        """Renew the lease during a long turn; raise if it was lost."""
        interval = self._lease_seconds * HEARTBEAT_RATIO
        if time.monotonic() - last < interval:
            return last

        async with unit_of_work() as session:
            alive = await RunRepository(session).heartbeat(
                claimed.node_id,
                lease_token=claimed.lease_token,
                lease_seconds=self._lease_seconds,
            )
        if not alive:
            await self._runtime.cancel(str(claimed.execution_id))
            raise LeaseLostError
        return time.monotonic()

    # --- step 3: settle ---------------------------------------------------

    async def _settle_success(self, claimed: ClaimedNode, outcome: NodeOutcome) -> str:
        max_chars = (
            claimed.policies.guardrails.max_output_chars
            if claimed.policies
            else self._settings.max_turn_output_chars
        )
        # Egress screening happens before truncation and before anything is
        # persisted: a redacted secret must never reach the row, the event
        # stream, or a delivered message.
        egress = self._screen_output(claimed, outcome)
        if not egress.allowed:
            outcome.guardrail_verdicts.append(egress)
            return await self._settle_failure(
                claimed,
                NodeOutcome(
                    failure=("guardrail_blocked", egress.reason, False),
                    guardrail_verdicts=outcome.guardrail_verdicts,
                ),
            )
        if egress.is_noteworthy:
            outcome.guardrail_verdicts.append(egress)

        text = egress.content[:max_chars]
        truncated = len(egress.content) > len(text)
        output = {"text": text, "data": outcome.data, "truncated": truncated}

        effects = SideEffects()
        failure: tuple[str, str] | None = None

        async with unit_of_work() as session:
            runs = RunRepository(session)
            committed = await runs.complete(
                claimed.node_id,
                lease_token=claimed.lease_token,
                output=output,
                input_tokens=outcome.input_tokens,
                output_tokens=outcome.output_tokens,
            )
            if not committed:
                # Lost the lease while finishing: another worker owns this node
                # now, so this result must be discarded rather than committed.
                logger.warning("node.commit_rejected", reason="stale_lease")
                return "stale"

            events = EventService(session)
            self._record_guardrails(session, claimed, outcome, events)
            await self._persist_memories(session, claimed, outcome, events, output_text=text)
            await self._persist_messages(session, claimed, outcome, events, effects)
            await self._persist_channel_output(session, claimed, outcome, events, effects)

            events.append(
                workspace_id=claimed.workspace_id,
                type=event_types.NODE_SUCCEEDED,
                payload={
                    "runNodeId": str(claimed.node_id),
                    "nodeKey": claimed.node_key,
                    "nodeType": claimed.node_type.value,
                    "iteration": claimed.iteration,
                    "outputChars": len(text),
                    "truncated": truncated,
                },
                correlation_id=claimed.correlation_id,
                run_id=claimed.run_id,
                run_node_id=claimed.node_id,
                agent_id=claimed.agent_id if claimed.is_agent_node else None,
            )

            try:
                advanced = await self._advance(session, claimed, output, events)
                for node_id in advanced.created_node_ids:
                    effects.enqueue_node(node_id)
            except LoopExhaustedError as exhausted:
                failure = (
                    "workflow_iteration_limit",
                    (
                        f"The feedback loop reached its limit of "
                        f"{exhausted.max_iterations} iterations."
                    ),
                )
            except NodeBudgetExhaustedError:
                failure = (
                    "workflow_node_limit",
                    "The run reached its maxNodeExecutions limit.",
                )

            if failure is not None:
                await self._fail_run(session, claimed, events, failure)
            else:
                await self._refresh_run_status(session, claimed, events, output=output)

            effects.notifications.merge(events.pending)

        RUNTIME_TOKENS.labels(self._runtime.kind, "input").inc(outcome.input_tokens)
        RUNTIME_TOKENS.labels(self._runtime.kind, "output").inc(outcome.output_tokens)
        await flush(effects)
        return "failed" if failure else "succeeded"

    def _screen_output(self, claimed: ClaimedNode, outcome: NodeOutcome) -> GuardrailVerdict:
        """Apply the egress guardrail, or pass the text through unchanged.

        A node without a policy snapshot is a pure node - a router or a merge -
        whose output is the platform's own structured data, not model output.
        """
        if claimed.policies is None:
            return GuardrailVerdict(
                stage=GuardrailStage.EGRESS,
                decision=GuardrailDecision.ALLOW,
                content=outcome.text,
            )
        return check_egress(outcome.text, claimed.policies.guardrails)

    def _record_guardrails(
        self,
        session: AsyncSession,
        claimed: ClaimedNode,
        outcome: NodeOutcome,
        events: EventService,
    ) -> None:
        """Persist the turn's guardrail decisions with the turn itself."""
        if not outcome.guardrail_verdicts:
            return

        guardrails = GuardrailService(session, workspace_id=claimed.workspace_id)
        policy = claimed.policies.guardrails if claimed.policies else None
        for verdict in outcome.guardrail_verdicts:
            guardrails.record(
                verdict,
                policy=policy,
                agent_id=claimed.agent_id if claimed.is_agent_node else None,
                run_id=claimed.run_id,
                run_node_id=claimed.node_id,
                correlation_id=claimed.correlation_id,
                events=events,
            )

    async def _persist_memories(
        self,
        session: AsyncSession,
        claimed: ClaimedNode,
        outcome: NodeOutcome,
        events: EventService,
        *,
        output_text: str = "",
    ) -> None:
        if claimed.policies is None:
            return

        memories = MemoryService(session, workspace_id=claimed.workspace_id)
        stored = memories.persist_runtime_writes(
            claimed.agent_id,
            outcome.memory_writes,
            policy=claimed.policies.memory,
            run_id=claimed.run_id,
            run_node_id=claimed.node_id,
            scope_ref=str(claimed.run_id),
            conversation_id=claimed.conversation_id,
        )
        if claimed.conversation_id and claimed.is_agent_node:
            # Recorded from the *screened* output, so the thread can never
            # become a copy of something egress refused to publish.
            stored.extend(
                memories.record_turn(
                    claimed.agent_id,
                    conversation_id=claimed.conversation_id,
                    input_text=str(claimed.node_input.get("input", "")),
                    output_text=output_text,
                    policy=claimed.policies.memory,
                    run_id=claimed.run_id,
                    run_node_id=claimed.node_id,
                )
            )

        for memory in stored:
            events.append(
                workspace_id=claimed.workspace_id,
                type=event_types.MEMORY_WRITTEN,
                payload={"memoryId": str(memory.id), "kind": memory.kind},
                correlation_id=claimed.correlation_id,
                run_id=claimed.run_id,
                run_node_id=claimed.node_id,
                agent_id=claimed.agent_id,
            )

    async def _persist_messages(
        self,
        session: AsyncSession,
        claimed: ClaimedNode,
        outcome: NodeOutcome,
        events: EventService,
        effects: SideEffects,
    ) -> None:
        """Write the durable messages this turn asked to send.

        In the same transaction as the node's own completion, so there is no
        instant at which the turn succeeded but its messages do not exist. The
        delivery jobs are enqueued only after that transaction commits.
        """
        if not outcome.message_requests or claimed.policies is None:
            return

        messages = MessageService(session, workspace_id=claimed.workspace_id)
        enqueued = await messages.enqueue_from_runtime(
            outcome.message_requests,
            sender_agent_id=claimed.agent_id,
            sender_slug=claimed.agent_slug,
            guardrails=claimed.policies.guardrails,
            execution_id=claimed.execution_id,
            run_id=claimed.run_id,
            run_node_id=claimed.node_id,
            correlation_id=claimed.correlation_id,
            max_attempts=self._settings.delivery_max_attempts,
            events=events,
            guardrail_service=GuardrailService(session, workspace_id=claimed.workspace_id),
        )
        for message in enqueued:
            effects.enqueue_delivery(message.outbox_id)

    async def _persist_channel_output(
        self,
        session: AsyncSession,
        claimed: ClaimedNode,
        outcome: NodeOutcome,
        events: EventService,
        effects: SideEffects,
    ) -> None:
        """Record an outbound message durably, then queue its send.

        The order is the point. The row commits with the node execution, and the
        job is enqueued only afterwards by the caller's `flush`. A crash in
        between leaves a `pending` row the sweep finds; it never leaves a
        delivered message with no record, or a record no worker will ever pick
        up.
        """
        if outcome.channel_output is None:
            return

        recorded = await RunGraphRepository(session).record_channel_output(
            workspace_id=claimed.workspace_id,
            run_id=claimed.run_id,
            run_node_id=claimed.node_id,
            channel=outcome.channel_output.channel,
            destination=outcome.channel_output.destination,
            body=outcome.channel_output.body,
            max_attempts=self._settings.channel_delivery_max_attempts,
        )
        if recorded is None:
            return  # a redelivered job; the message is already recorded

        effects.enqueue_channel_output(recorded.id)

        events.append(
            workspace_id=claimed.workspace_id,
            type=event_types.CHANNEL_OUTPUT_RECORDED,
            payload={
                "channelOutputId": str(recorded.id),
                "channel": recorded.channel,
                "destination": recorded.destination,
                "bodyChars": len(recorded.body),
                "nodeKey": claimed.node_key,
            },
            correlation_id=claimed.correlation_id,
            run_id=claimed.run_id,
            run_node_id=claimed.node_id,
        )

    async def _advance(
        self,
        session: AsyncSession,
        claimed: ClaimedNode,
        output: dict[str, Any],
        events: EventService,
    ) -> AdvanceResult:
        """Resolve outgoing edges and create whatever became ready."""
        if claimed.definition is None:
            return AdvanceResult()  # an agent test turn has no graph to advance

        from yuno.services.workflows import agents_by_id

        navigator = GraphNavigator(claimed.definition)
        result = await navigator.advance(
            RunGraphRepository(session),
            workspace_id=claimed.workspace_id,
            run_id=claimed.run_id,
            source_key=claimed.node_key,
            source_iteration=claimed.iteration,
            source_node_id=claimed.node_id,
            output=output,
            run_input=claimed.run_input,
            agent_lookup=await agents_by_id(session, claimed.workspace_id),
        )

        for edge_id in result.taken_edge_ids:
            edge = claimed.definition.edge(edge_id)
            events.append(
                workspace_id=claimed.workspace_id,
                type=event_types.EDGE_TAKEN,
                payload={
                    "edgeId": edge_id,
                    "source": edge.source if edge else claimed.node_key,
                    "target": edge.target if edge else "",
                },
                correlation_id=claimed.correlation_id,
                run_id=claimed.run_id,
                run_node_id=claimed.node_id,
            )
        for edge_id in result.skipped_edge_ids:
            edge = claimed.definition.edge(edge_id)
            events.append(
                workspace_id=claimed.workspace_id,
                type=event_types.EDGE_SKIPPED,
                payload={
                    "edgeId": edge_id,
                    "source": edge.source if edge else claimed.node_key,
                    "target": edge.target if edge else "",
                },
                correlation_id=claimed.correlation_id,
                run_id=claimed.run_id,
                run_node_id=claimed.node_id,
            )
        for loop_key, iteration in result.loop_iterations.items():
            events.append(
                workspace_id=claimed.workspace_id,
                type=event_types.LOOP_ITERATION,
                payload={"loopKey": loop_key, "iteration": iteration},
                correlation_id=claimed.correlation_id,
                run_id=claimed.run_id,
                run_node_id=claimed.node_id,
            )

        for node_id in result.created_node_ids:
            created = await session.get(RunNode, node_id)
            if created is None:  # pragma: no cover
                continue
            events.append(
                workspace_id=claimed.workspace_id,
                type=event_types.NODE_QUEUED,
                payload={
                    "runNodeId": str(created.id),
                    "nodeKey": created.node_key,
                    "nodeType": created.node_type,
                    "iteration": created.iteration,
                },
                correlation_id=claimed.correlation_id,
                run_id=claimed.run_id,
                run_node_id=created.id,
                agent_id=created.agent_id,
            )
        return result

    async def _settle_failure(self, claimed: ClaimedNode, outcome: NodeOutcome) -> str:
        assert outcome.failure is not None
        code, message, retryable = outcome.failure
        # A runtime retry re-runs the same node execution; it never advances the
        # workflow iteration, which is a separate, graph-level concept.
        can_retry = retryable and claimed.attempt < claimed.max_attempts
        effects = SideEffects()

        async with unit_of_work() as session:
            runs = RunRepository(session)
            events = EventService(session)
            # Recorded on the failure path too: a turn blocked by a guardrail
            # must leave the same audit trail as one that was merely redacted.
            self._record_guardrails(session, claimed, outcome, events)

            if can_retry:
                available_at = next_attempt_at(claimed.attempt)
                committed = await runs.fail(
                    claimed.node_id,
                    lease_token=claimed.lease_token,
                    status=RunNodeStatus.RETRY_WAIT,
                    error_code=code,
                    error_message=message,
                    available_at=available_at,
                )
                if not committed:
                    logger.warning("node.commit_rejected", reason="stale_lease")
                    return "stale"

                events.append(
                    workspace_id=claimed.workspace_id,
                    type=event_types.NODE_RETRY_SCHEDULED,
                    payload={
                        "runNodeId": str(claimed.node_id),
                        "nodeKey": claimed.node_key,
                        "iteration": claimed.iteration,
                        "attempt": claimed.attempt,
                        "maxAttempts": claimed.max_attempts,
                        "errorCode": code,
                        "availableAt": available_at.isoformat(),
                    },
                    correlation_id=claimed.correlation_id,
                    run_id=claimed.run_id,
                    run_node_id=claimed.node_id,
                    agent_id=claimed.agent_id if claimed.is_agent_node else None,
                )
            else:
                committed = await runs.fail(
                    claimed.node_id,
                    lease_token=claimed.lease_token,
                    status=RunNodeStatus.FAILED,
                    error_code=code,
                    error_message=message,
                )
                if not committed:
                    logger.warning("node.commit_rejected", reason="stale_lease")
                    return "stale"

                events.append(
                    workspace_id=claimed.workspace_id,
                    type=event_types.NODE_FAILED,
                    payload={
                        "runNodeId": str(claimed.node_id),
                        "nodeKey": claimed.node_key,
                        "iteration": claimed.iteration,
                        "errorCode": code,
                        "errorMessage": message,
                        "attempt": claimed.attempt,
                    },
                    correlation_id=claimed.correlation_id,
                    run_id=claimed.run_id,
                    run_node_id=claimed.node_id,
                    agent_id=claimed.agent_id if claimed.is_agent_node else None,
                )
                if claimed.on_failure == "continue":
                    # The node policy says the run may proceed without this
                    # branch, so treat the failure as a dead path.
                    await self._skip_branch(session, claimed, events)
                    await self._refresh_run_status(session, claimed, events)
                else:
                    await self._fail_run(session, claimed, events, (code, message))

            effects.notifications.merge(events.pending)

        await flush(effects)
        return "retry_scheduled" if can_retry else "failed"

    async def _skip_branch(
        self, session: AsyncSession, claimed: ClaimedNode, events: EventService
    ) -> None:
        """Resolve a failed-but-tolerated node's outgoing edges as dead."""
        if claimed.definition is None:
            return
        navigator = GraphNavigator(claimed.definition)
        result = AdvanceResult()
        await navigator.propagate_dead_path(
            RunGraphRepository(session),
            workspace_id=claimed.workspace_id,
            run_id=claimed.run_id,
            node_key=claimed.node_key,
            iteration=claimed.iteration,
            result=result,
        )
        for edge_id in result.skipped_edge_ids:
            events.append(
                workspace_id=claimed.workspace_id,
                type=event_types.EDGE_SKIPPED,
                payload={"edgeId": edge_id, "reason": "node_failed_continue"},
                correlation_id=claimed.correlation_id,
                run_id=claimed.run_id,
                run_node_id=claimed.node_id,
            )

    # --- run status -------------------------------------------------------

    async def _fail_run(
        self,
        session: AsyncSession,
        claimed: ClaimedNode,
        events: EventService,
        error: tuple[str, str],
    ) -> None:
        runs = RunRepository(session)
        await runs.cancel_pending_nodes(claimed.run_id)
        moved = await runs.set_run_status(
            claimed.run_id,
            expected=[RunStatus.PENDING, RunStatus.RUNNING],
            new_status=RunStatus.FAILED,
            error_code=error[0],
            error_message=error[1],
        )
        if moved:
            events.append(
                workspace_id=claimed.workspace_id,
                type=event_types.RUN_FAILED,
                payload={
                    "runId": str(claimed.run_id),
                    "status": RunStatus.FAILED.value,
                    "errorCode": error[0],
                    "errorMessage": error[1],
                },
                correlation_id=claimed.correlation_id,
                run_id=claimed.run_id,
            )

    async def _refresh_run_status(
        self,
        session: AsyncSession,
        claimed: ClaimedNode,
        events: EventService,
        *,
        output: dict[str, Any] | None = None,
    ) -> None:
        """Derive the run's status from its nodes and emit the terminal event."""
        runs = RunRepository(session)
        run = await session.get(WorkflowRun, claimed.run_id)
        if run is None:  # pragma: no cover
            return

        statuses = await runs.node_statuses(claimed.run_id)
        derived = derive_run_status(statuses, cancel_requested=run.cancel_requested_at is not None)
        if not derived.is_terminal or RunStatus(run.status).is_terminal:
            return

        error: tuple[str, str] | None = None
        # Every node finished but no branch reached an end node means a router
        # declined every path. Reporting success would hide that.
        if (
            derived is RunStatus.SUCCEEDED
            and claimed.definition is not None
            and not await self._reached_terminal(session, claimed)
        ):
            derived = RunStatus.FAILED
            error = (
                "workflow_no_terminal_branch",
                "The run finished without reaching an end node.",
            )

        await runs.set_run_status(
            run.id,
            expected=[RunStatus.PENDING, RunStatus.RUNNING],
            new_status=derived,
            output=output if derived is RunStatus.SUCCEEDED else None,
            error_code=error[0] if error else None,
            error_message=error[1] if error else None,
        )
        events.append(
            workspace_id=claimed.workspace_id,
            type=_RUN_TERMINAL_EVENTS[derived],
            payload={
                "runId": str(run.id),
                "status": derived.value,
                **({"errorCode": error[0], "errorMessage": error[1]} if error else {}),
            },
            correlation_id=claimed.correlation_id,
            run_id=run.id,
        )

    async def _reached_terminal(self, session: AsyncSession, claimed: ClaimedNode) -> bool:
        assert claimed.definition is not None
        terminal_keys = {node.id for node in claimed.definition.nodes if node.type is NodeType.END}
        if not terminal_keys:  # pragma: no cover - publish validation requires one
            return True

        nodes = await RunRepository(session).list_nodes(claimed.run_id)
        return any(
            node.node_key in terminal_keys and node.status == RunNodeStatus.SUCCEEDED.value
            for node in nodes
        )


_RUN_TERMINAL_EVENTS: dict[RunStatus, str] = {
    RunStatus.SUCCEEDED: event_types.RUN_SUCCEEDED,
    RunStatus.FAILED: event_types.RUN_FAILED,
    RunStatus.CANCELLED: event_types.RUN_CANCELLED,
    RunStatus.TIMED_OUT: event_types.RUN_TIMED_OUT,
}


__all__ = ["ClaimedNode", "ExecutionService", "LeaseLostError"]
