"""Graph advancement.

After a node execution settles, this decides what happens next: which outgoing
edges fire, which are dead, whether a merge can proceed, whether a bounded loop
re-enters, and which downstream node executions to create.

Three rules make it safe under at-least-once delivery:

* **Every decision is written before it is acted on.** An edge resolution row
  exists before the downstream node is created, so a redelivered job re-derives
  the same answer instead of inventing a new one.
* **Creation is conditional.** Node executions are inserted with
  `ON CONFLICT DO NOTHING` on `(run_id, node_key, iteration)`, so two workers
  finishing sibling branches cannot both create the merge.
* **Dead paths are resolved, not ignored.** A branch a router declined is
  recorded as `skipped` and propagated, so a downstream merge stops waiting
  instead of hanging until the run deadline.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from yuno.core.logging import get_logger
from yuno.db.models.agent import Agent
from yuno.db.models.run import RunNode
from yuno.db.repositories.workflow import RunGraphRepository
from yuno.domain.enums import EdgeResolution, NodeType, RunNodeStatus
from yuno.domain.policies import NodeOverrides
from yuno.domain.workflow import (
    AgentConfig,
    OtherwiseCondition,
    RouterConfig,
    WorkflowDefinition,
    WorkflowEdge,
    evaluate_condition,
)
from yuno.domain.workflow_graph import GraphAnalysis, analyse

logger = get_logger("yuno.graph")

TRIGGER_ROOT_ITERATION = 0
DEFAULT_MAX_ATTEMPTS = 3


class LoopExhaustedError(Exception):
    """A bounded feedback loop reached `maxIterations`."""

    def __init__(self, loop_key: str, max_iterations: int) -> None:
        super().__init__(f"loop '{loop_key}' reached its limit of {max_iterations} iterations")
        self.loop_key = loop_key
        self.max_iterations = max_iterations


class NodeBudgetExhaustedError(Exception):
    """The run reached `maxNodeExecutions`."""


@dataclass
class AdvanceResult:
    """What advancing the graph produced."""

    created_node_ids: list[uuid.UUID] = field(default_factory=list)
    taken_edge_ids: list[str] = field(default_factory=list)
    skipped_edge_ids: list[str] = field(default_factory=list)
    loop_iterations: dict[str, int] = field(default_factory=dict)

    @property
    def advanced(self) -> bool:
        return bool(self.created_node_ids)


class GraphNavigator:
    """Stateless helper over one published definition."""

    def __init__(self, definition: WorkflowDefinition) -> None:
        self.definition = definition
        self.graph: GraphAnalysis = analyse(definition)

    # --- node creation ----------------------------------------------------

    async def create_node_execution(
        self,
        repository: RunGraphRepository,
        *,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        node_key: str,
        iteration: int,
        node_input: dict[str, Any],
        agent_lookup: dict[str, Agent],
    ) -> RunNode | None:
        """Create one node execution, reserving budget first.

        Returns `None` when the execution already exists - the normal outcome of
        a duplicate delivery or a racing sibling branch.
        """
        node = self.definition.node(node_key)
        if node is None:  # pragma: no cover - publish validation guarantees this
            raise ValueError(f"node '{node_key}' is not part of this definition")

        existing = await repository.get_node(run_id, node_key, iteration)
        if existing is not None:
            return None

        if not await repository.claim_node_budget(run_id):
            raise NodeBudgetExhaustedError

        agent, policy_snapshot, max_attempts = self._agent_context(node, agent_lookup)

        return await repository.create_node(
            workspace_id=workspace_id,
            run_id=run_id,
            node_key=node_key,
            node_type=node.type.value,
            iteration=iteration,
            agent_id=agent.id if agent else None,
            status=RunNodeStatus.QUEUED.value,
            node_input=node_input,
            policy_snapshot=policy_snapshot,
            max_attempts=max_attempts,
            queued_at=datetime.now(UTC),
        )

    def _agent_context(
        self, node: Any, agent_lookup: dict[str, Agent]
    ) -> tuple[Agent | None, dict[str, Any], int]:
        """Resolve the agent and freeze its policy onto the node execution."""
        if node.type is not NodeType.AGENT:
            return None, {}, 1

        from yuno.services.agents import policies_of

        config = AgentConfig.model_validate(node.config)
        agent = agent_lookup.get(config.agent_id)
        if agent is None:
            # Publish validation checked this; if the agent vanished afterwards
            # the node fails loudly at execution time rather than silently.
            return None, {}, config.max_attempts or DEFAULT_MAX_ATTEMPTS

        policies = policies_of(agent)
        runtime = policies.runtime
        if config.timeout_seconds:
            runtime = runtime.model_copy(update={"timeout_seconds": config.timeout_seconds})

        snapshot = policies.model_copy(
            update={
                "runtime": runtime,
                "node": NodeOverrides(
                    input_template=config.input_template, on_failure=config.on_failure
                ),
            }
        )
        max_attempts = config.max_attempts or runtime.max_attempts
        return agent, snapshot.model_dump(mode="json"), max_attempts

    # --- advancement ------------------------------------------------------

    async def advance(
        self,
        repository: RunGraphRepository,
        *,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        source_key: str,
        source_iteration: int,
        source_node_id: uuid.UUID,
        output: dict[str, Any],
        run_input: dict[str, Any],
        agent_lookup: dict[str, Agent],
    ) -> AdvanceResult:
        """Resolve this node's outgoing edges and create whatever is now ready."""
        result = AdvanceResult()
        outgoing = self.definition.outgoing(source_key)
        if not outgoing:
            return result

        context = self._routing_context(source_key, source_iteration, output, run_input)
        decisions = self._decide(source_key, outgoing, context)

        for edge in outgoing:
            taken = edge.id in decisions
            target_iteration = await self._target_iteration(
                repository,
                workspace_id=workspace_id,
                run_id=run_id,
                edge=edge,
                taken=taken,
            )
            resolution = EdgeResolution.TAKEN if taken else EdgeResolution.SKIPPED
            await repository.resolve_edge(
                workspace_id=workspace_id,
                run_id=run_id,
                edge_id=edge.id,
                source_key=edge.source,
                target_key=edge.target,
                source_iteration=source_iteration,
                target_iteration=target_iteration,
                resolution=resolution,
                source_run_node_id=source_node_id,
            )
            (result.taken_edge_ids if taken else result.skipped_edge_ids).append(edge.id)

            if self.graph.is_feedback(edge.id) and taken:
                result.loop_iterations[self.graph.iteration_scope(edge.target)] = target_iteration

            await self._settle_target(
                repository,
                workspace_id=workspace_id,
                run_id=run_id,
                edge=edge,
                target_iteration=target_iteration,
                output=output,
                run_input=run_input,
                agent_lookup=agent_lookup,
                result=result,
            )

        return result

    def _decide(
        self, source_key: str, outgoing: list[WorkflowEdge], context: dict[str, Any]
    ) -> set[str]:
        """Which outgoing edges fire. Deterministic for a given context."""
        node = self.definition.node(source_key)
        ordered = sorted(outgoing, key=lambda edge: edge.id)

        if node is not None and node.type is NodeType.ROUTER:
            config = RouterConfig.model_validate(node.config)
            matches = [
                edge
                for edge in ordered
                if not isinstance(edge.condition, OtherwiseCondition)
                and evaluate_condition(edge.condition, context)
            ]
            if matches:
                return {matches[0].id} if config.mode == "first_match" else {e.id for e in matches}
            default = next(
                (edge for edge in ordered if isinstance(edge.condition, OtherwiseCondition)), None
            )
            return {default.id} if default else set()

        # Non-router: every edge whose own condition holds fires, which is what
        # makes a fan-out into parallel branches work.
        return {edge.id for edge in ordered if evaluate_condition(edge.condition, context)}

    async def _target_iteration(
        self,
        repository: RunGraphRepository,
        *,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        edge: WorkflowEdge,
        taken: bool,
    ) -> int:
        """The iteration the target executes at.

        Forward edges reuse the target loop's current iteration. A taken
        feedback edge increments its loop first - that increment is the thing
        `maxIterations` bounds.
        """
        scope = self.graph.iteration_scope(edge.target)

        if not self.graph.is_feedback(edge.id):
            return await repository.loop_iteration(run_id, scope)

        loop = self.graph.loop_for_edge(edge.id)
        current = await repository.loop_iteration(run_id, loop.key if loop else scope)
        if not taken or loop is None:
            # A declined feedback edge is recorded against the iteration it
            # would have created, so it can never collide with a taken one.
            return current + 1

        bumped = await repository.bump_loop(
            workspace_id=workspace_id,
            run_id=run_id,
            loop_key=loop.key,
            max_iterations=loop.max_iterations or 1,
        )
        if bumped is None:
            raise LoopExhaustedError(loop.key, loop.max_iterations or 1)
        return bumped

    async def _settle_target(
        self,
        repository: RunGraphRepository,
        *,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        edge: WorkflowEdge,
        target_iteration: int,
        output: dict[str, Any],
        run_input: dict[str, Any],
        agent_lookup: dict[str, Agent],
        result: AdvanceResult,
    ) -> None:
        """Start the target if it is ready, or propagate the dead path."""
        target = self.definition.node(edge.target)
        if target is None:  # pragma: no cover - publish validation guarantees this
            return

        readiness = await self._readiness(repository, run_id, target.id, target_iteration)

        if readiness == "waiting":
            return

        if readiness == "dead":
            await self.propagate_dead_path(
                repository,
                workspace_id=workspace_id,
                run_id=run_id,
                node_key=target.id,
                iteration=target_iteration,
                result=result,
            )
            return

        node_input = await self._build_input(
            repository,
            run_id=run_id,
            target_key=target.id,
            target_iteration=target_iteration,
            source_key=edge.source,
            source_output=output,
            run_input=run_input,
        )
        created = await self.create_node_execution(
            repository,
            workspace_id=workspace_id,
            run_id=run_id,
            node_key=target.id,
            iteration=target_iteration,
            node_input=node_input,
            agent_lookup=agent_lookup,
        )
        if created is not None:
            result.created_node_ids.append(created.id)

    async def _readiness(
        self,
        repository: RunGraphRepository,
        run_id: uuid.UUID,
        node_key: str,
        iteration: int,
    ) -> str:
        """`ready`, `waiting`, or `dead` for one node execution.

        A merge waits for every inbound branch it can still hear from; anything
        else starts as soon as one inbound edge is taken.

        "Dead" is only correct when nothing can revive the node later. A node
        downstream of a loop exit is declined on every rejected lap and taken on
        the lap that approves, so declaring it dead on the first pass would
        strand the rest of the graph.
        """
        node = self.definition.node(node_key)
        resolutions = await repository.edge_resolutions(run_id, node_key, iteration)

        if node is not None and node.type is NodeType.MERGE:
            join_edges = self.graph.join_edges(node_key)
            if any(edge.id not in resolutions for edge in join_edges):
                return "waiting"
            taken = any(resolutions.get(edge.id) is EdgeResolution.TAKEN for edge in join_edges)
            if taken:
                return "ready"
            return await self._dead_or_waiting(repository, run_id, node_key)

        if any(value is EdgeResolution.TAKEN for value in resolutions.values()):
            return "ready"

        inbound = self.graph.join_edges(node_key)
        if inbound and all(edge.id in resolutions for edge in inbound):
            return await self._dead_or_waiting(repository, run_id, node_key)
        return "waiting"

    async def _dead_or_waiting(
        self, repository: RunGraphRepository, run_id: uuid.UUID, node_key: str
    ) -> str:
        """Distinguish a genuinely dead branch from one a loop can still revive.

        If any inbound edge comes from inside a bounded loop that has laps left,
        the branch may yet fire, so the node stays `waiting` rather than being
        eliminated. Without this a `router -> reply` exit is skipped on the
        rejected lap and can never be taken on the approving one, because the
        skip has already claimed the edge resolution.
        """
        for edge in self.definition.incoming(node_key):
            loop = self.graph.loop_of_node.get(edge.source)
            if loop is None or loop.max_iterations is None:
                continue
            current = await repository.loop_iteration(run_id, loop.key)
            if current < loop.max_iterations:
                return "waiting"
        return "dead"

    async def propagate_dead_path(
        self,
        repository: RunGraphRepository,
        *,
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
        node_key: str,
        iteration: int,
        result: AdvanceResult,
    ) -> None:
        """Mark a skipped node's outgoing edges skipped, and keep going.

        Without this a merge downstream of a declined branch would wait for a
        branch that is never coming. Only forward edges are followed, so the
        walk always terminates.
        """
        pending: list[tuple[str, int]] = [(node_key, iteration)]
        seen: set[tuple[str, int]] = set()

        while pending:
            key, current_iteration = pending.pop()
            if (key, current_iteration) in seen:
                continue
            seen.add((key, current_iteration))

            for edge in self.definition.outgoing(key):
                if self.graph.is_feedback(edge.id):
                    continue
                target_iteration = await repository.loop_iteration(
                    run_id, self.graph.iteration_scope(edge.target)
                )
                recorded = await repository.resolve_edge(
                    workspace_id=workspace_id,
                    run_id=run_id,
                    edge_id=edge.id,
                    source_key=edge.source,
                    target_key=edge.target,
                    source_iteration=current_iteration,
                    target_iteration=target_iteration,
                    resolution=EdgeResolution.SKIPPED,
                )
                if not recorded:
                    continue
                result.skipped_edge_ids.append(edge.id)

                readiness = await self._readiness(repository, run_id, edge.target, target_iteration)
                if readiness == "dead":
                    pending.append((edge.target, target_iteration))

    # --- inputs -----------------------------------------------------------

    async def _build_input(
        self,
        repository: RunGraphRepository,
        *,
        run_id: uuid.UUID,
        target_key: str,
        target_iteration: int,
        source_key: str,
        source_output: dict[str, Any],
        run_input: dict[str, Any],
    ) -> dict[str, Any]:
        """Assemble the input a node execution sees.

        A merge collects every branch that actually fired, keyed by source node,
        which is the `by_source_key` strategy from the definition.
        """
        target = self.definition.node(target_key)
        context = dict(run_input.get("context", {}))
        upstream: dict[str, Any] = {source_key: source_output}

        if target is not None and target.type is NodeType.MERGE:
            upstream = {}
            resolutions = await repository.edge_resolutions(run_id, target_key, target_iteration)
            for edge in self.graph.join_edges(target_key):
                if resolutions.get(edge.id) is not EdgeResolution.TAKEN:
                    continue
                source_node = await self._latest_completed(repository, run_id, edge.source)
                if source_node is not None:
                    upstream[edge.source] = source_node.output_json or {}
            # The branch that triggered readiness may not be committed as a row
            # yet from this transaction's perspective; make sure it is present.
            upstream.setdefault(source_key, source_output)

        primary = _primary_text(upstream, source_key, run_input)
        return {
            "input": primary,
            "context": context,
            "upstream": upstream,
            "iteration": target_iteration,
            "runInput": run_input.get("input", ""),
        }

    async def _latest_completed(
        self, repository: RunGraphRepository, run_id: uuid.UUID, node_key: str
    ) -> RunNode | None:
        """The most recent successful execution of a node, across iterations."""
        scope = self.graph.iteration_scope(node_key)
        iteration = await repository.loop_iteration(run_id, scope)
        while iteration >= 0:
            node = await repository.get_node(run_id, node_key, iteration)
            if node is not None and node.status == RunNodeStatus.SUCCEEDED.value:
                return node
            iteration -= 1
        return None

    def _routing_context(
        self,
        source_key: str,
        source_iteration: int,
        output: dict[str, Any],
        run_input: dict[str, Any],
    ) -> dict[str, Any]:
        """The document edge conditions are evaluated against."""
        node = self.definition.node(source_key)
        return {
            "output": output,
            "input": run_input,
            "node": {
                "key": source_key,
                "iteration": source_iteration,
                "type": node.type.value if node else "",
            },
        }


def _primary_text(upstream: dict[str, Any], source_key: str, run_input: dict[str, Any]) -> str:
    """The text a node treats as its main input.

    Falls back to the run input so a node wired directly to the trigger, or one
    whose upstream produced no text, still has something to work with.
    """
    preferred = upstream.get(source_key) or {}
    text = preferred.get("text") if isinstance(preferred, dict) else None
    if isinstance(text, str) and text.strip():
        return text

    for value in upstream.values():
        candidate = value.get("text") if isinstance(value, dict) else None
        if isinstance(candidate, str) and candidate.strip():
            return candidate

    return str(run_input.get("input", ""))


__all__ = [
    "DEFAULT_MAX_ATTEMPTS",
    "TRIGGER_ROOT_ITERATION",
    "AdvanceResult",
    "GraphNavigator",
    "LoopExhaustedError",
    "NodeBudgetExhaustedError",
]
