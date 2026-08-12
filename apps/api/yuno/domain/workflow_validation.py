"""Publish-time graph validation.

Drafts may be incomplete; only a definition that passes every rule here can
become an immutable published version. Each issue names the node or edge it
concerns so the editor can highlight exactly what is wrong, and carries a stable
`code` so the UI never has to parse prose.

The rules implement ARCHITECTURE.md section 7: one trigger, no dangling edges,
reachability, a reachable terminal path, valid router conditions, valid merge
configuration, limits inside platform bounds, and cycles only as explicitly
bounded feedback loops with a conditional exit.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import ValidationError

from yuno.domain.enums import NodeType
from yuno.domain.workflow import (
    MAX_LOOP_ITERATIONS,
    AlwaysCondition,
    MergeConfig,
    OtherwiseCondition,
    WorkflowDefinition,
)
from yuno.domain.workflow_graph import GraphAnalysis, analyse

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    severity: Severity = "error"
    node_id: str | None = None
    edge_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def as_payload(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "severity": self.severity,
            "nodeId": self.node_id,
            "edgeId": self.edge_id,
            "details": self.details,
        }


@dataclass(frozen=True)
class ValidationReport:
    issues: list[ValidationIssue]

    @property
    def errors(self) -> list[ValidationIssue]:
        return [issue for issue in self.issues if issue.severity == "error"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [issue for issue in self.issues if issue.severity == "warning"]

    @property
    def is_valid(self) -> bool:
        return not self.errors

    def as_payload(self) -> dict[str, Any]:
        return {
            "valid": self.is_valid,
            "issues": [issue.as_payload() for issue in self.issues],
        }


class AgentLookup:
    """Answers whether a referenced agent exists and may run.

    Passed in rather than queried here so the domain layer stays free of
    database access; the workflow service supplies a snapshot.
    """

    def __init__(self, active_ids: set[str], known_ids: set[str] | None = None) -> None:
        self._active = active_ids
        self._known = known_ids if known_ids is not None else set(active_ids)

    def exists(self, agent_id: str) -> bool:
        return agent_id in self._known

    def is_active(self, agent_id: str) -> bool:
        return agent_id in self._active

    @classmethod
    def permissive(cls) -> AgentLookup:
        """Skip agent checks. Used only where agents are validated elsewhere."""
        return _PermissiveLookup()


class _PermissiveLookup(AgentLookup):
    def __init__(self) -> None:
        super().__init__(set(), set())

    def exists(self, agent_id: str) -> bool:
        return True

    def is_active(self, agent_id: str) -> bool:
        return True


def validate_definition(
    definition: WorkflowDefinition, *, agents: AgentLookup | None = None
) -> ValidationReport:
    """Check every publish rule. Structure problems short-circuit the rest."""
    lookup = agents or AgentLookup.permissive()
    issues: list[ValidationIssue] = []

    issues.extend(_check_identity(definition))
    if any(issue.code in _STRUCTURAL_CODES for issue in issues):
        # Duplicate or dangling references make graph analysis meaningless.
        return ValidationReport(issues)

    issues.extend(_check_trigger(definition))
    issues.extend(_check_node_configuration(definition, lookup))
    issues.extend(_check_router_conditions(definition))
    issues.extend(_check_merge_configuration(definition))
    issues.extend(_check_limits(definition))

    graph = analyse(definition)
    issues.extend(_check_reachability(definition, graph))
    issues.extend(_check_terminal_paths(definition, graph))
    issues.extend(_check_loops(definition, graph))

    return ValidationReport(issues)


_STRUCTURAL_CODES = frozenset(
    {"duplicate_node_id", "duplicate_edge_id", "dangling_edge", "empty_graph"}
)


def _check_identity(definition: WorkflowDefinition) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []

    if not definition.nodes:
        return [
            ValidationIssue(
                "empty_graph", "A workflow needs at least a trigger and one terminal node."
            )
        ]

    for key, count in Counter(node.id for node in definition.nodes).items():
        if count > 1:
            issues.append(
                ValidationIssue(
                    "duplicate_node_id",
                    f"Node id '{key}' is used {count} times. Node ids must be unique.",
                    node_id=key,
                )
            )

    for key, count in Counter(edge.id for edge in definition.edges).items():
        if count > 1:
            issues.append(
                ValidationIssue(
                    "duplicate_edge_id",
                    f"Edge id '{key}' is used {count} times. Edge ids must be unique.",
                    edge_id=key,
                )
            )

    known = {node.id for node in definition.nodes}
    for edge in definition.edges:
        for endpoint, key in (("source", edge.source), ("target", edge.target)):
            if key not in known:
                issues.append(
                    ValidationIssue(
                        "dangling_edge",
                        f"Edge '{edge.id}' points at '{key}', which is not a node.",
                        edge_id=edge.id,
                        details={"endpoint": endpoint, "missingNodeId": key},
                    )
                )

    connections = Counter((edge.source, edge.target) for edge in definition.edges)
    for (source, target), count in connections.items():
        if count > 1:
            issues.append(
                ValidationIssue(
                    "duplicate_edge",
                    f"There are {count} edges from '{source}' to '{target}'. Keep one.",
                    details={"source": source, "target": target},
                )
            )

    return issues


def _check_trigger(definition: WorkflowDefinition) -> list[ValidationIssue]:
    triggers = definition.nodes_of_type(NodeType.TRIGGER)
    if not triggers:
        return [
            ValidationIssue("missing_trigger", "A workflow must have exactly one trigger node.")
        ]
    if len(triggers) > 1:
        return [
            ValidationIssue(
                "multiple_triggers",
                f"Found {len(triggers)} trigger nodes. A workflow must have exactly one.",
                node_id=trigger.id,
            )
            for trigger in triggers
        ]

    trigger = triggers[0]
    if definition.incoming(trigger.id):
        return [
            ValidationIssue(
                "trigger_has_inbound_edge",
                "The trigger node cannot have inbound edges.",
                node_id=trigger.id,
            )
        ]
    return []


def _check_node_configuration(
    definition: WorkflowDefinition, agents: AgentLookup
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []

    for node in definition.nodes:
        try:
            typed = node.typed_config()
        except ValidationError as exc:
            issues.extend(
                ValidationIssue(
                    "invalid_node_config",
                    f"{'.'.join(str(part) for part in error['loc']) or 'config'}: {error['msg']}",
                    node_id=node.id,
                    details={"nodeType": node.type.value},
                )
                for error in exc.errors()
            )
            continue

        if node.type is NodeType.AGENT:
            agent_id = getattr(typed, "agent_id", "")
            if not agents.exists(agent_id):
                issues.append(
                    ValidationIssue(
                        "unknown_agent",
                        f"Node '{node.id}' references an agent that does not exist.",
                        node_id=node.id,
                        details={"agentId": agent_id},
                    )
                )
            elif not agents.is_active(agent_id):
                issues.append(
                    ValidationIssue(
                        "agent_not_active",
                        f"Node '{node.id}' references an agent that is disabled or archived.",
                        node_id=node.id,
                        details={"agentId": agent_id},
                    )
                )

        if node.type is NodeType.END and definition.outgoing(node.id):
            issues.append(
                ValidationIssue(
                    "end_has_outbound_edge",
                    "An end node cannot have outbound edges.",
                    node_id=node.id,
                )
            )

        if node.type not in {NodeType.TRIGGER} and not definition.incoming(node.id):
            issues.append(
                ValidationIssue(
                    "orphan_node",
                    f"Node '{node.id}' has no inbound edge, so it can never run.",
                    node_id=node.id,
                )
            )

    return issues


def _check_router_conditions(definition: WorkflowDefinition) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []

    for node in definition.nodes_of_type(NodeType.ROUTER):
        outgoing = definition.outgoing(node.id)
        if len(outgoing) < 2:
            issues.append(
                ValidationIssue(
                    "router_needs_branches",
                    f"Router '{node.id}' needs at least two outgoing edges to choose between.",
                    node_id=node.id,
                )
            )

        defaults = [edge for edge in outgoing if isinstance(edge.condition, OtherwiseCondition)]
        if len(defaults) > 1:
            issues.extend(
                ValidationIssue(
                    "multiple_default_branches",
                    f"Router '{node.id}' has more than one 'otherwise' branch.",
                    node_id=node.id,
                    edge_id=edge.id,
                )
                for edge in defaults
            )

        unconditional = [edge for edge in outgoing if isinstance(edge.condition, AlwaysCondition)]
        if unconditional and len(outgoing) > 1:
            issues.extend(
                ValidationIssue(
                    "router_edge_unconditional",
                    (
                        f"Edge '{edge.id}' leaves router '{node.id}' unconditionally, "
                        "which makes routing ambiguous. Use a condition or 'otherwise'."
                    ),
                    node_id=node.id,
                    edge_id=edge.id,
                )
                for edge in unconditional
            )

        if outgoing and not defaults and not unconditional:
            issues.append(
                ValidationIssue(
                    "router_without_default",
                    (
                        f"Router '{node.id}' has no 'otherwise' branch, so a run can "
                        "stall when nothing matches."
                    ),
                    severity="warning",
                    node_id=node.id,
                )
            )

    # 'otherwise' only means something on a router.
    router_keys = {node.id for node in definition.nodes_of_type(NodeType.ROUTER)}
    issues.extend(
        ValidationIssue(
            "otherwise_outside_router",
            f"Edge '{edge.id}' uses 'otherwise' but '{edge.source}' is not a router.",
            edge_id=edge.id,
            node_id=edge.source,
        )
        for edge in definition.edges
        if isinstance(edge.condition, OtherwiseCondition) and edge.source not in router_keys
    )

    return issues


def _check_merge_configuration(definition: WorkflowDefinition) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []

    for node in definition.nodes_of_type(NodeType.MERGE):
        inbound = definition.incoming(node.id)
        if len(inbound) < 2:
            issues.append(
                ValidationIssue(
                    "merge_needs_branches",
                    f"Merge '{node.id}' needs at least two inbound edges to combine.",
                    node_id=node.id,
                )
            )

        try:
            config = MergeConfig.model_validate(node.config)
        except ValidationError:
            continue  # already reported by node configuration checks

        declared = set(config.sources)
        actual = {edge.source for edge in inbound}
        for missing in sorted(declared - actual):
            issues.append(
                ValidationIssue(
                    "merge_source_not_connected",
                    f"Merge '{node.id}' lists source '{missing}' but has no edge from it.",
                    node_id=node.id,
                    details={"source": missing},
                )
            )

    return issues


def _check_limits(definition: WorkflowDefinition) -> list[ValidationIssue]:
    """Limits are already range-checked by the model; flag unusable combinations."""
    issues: list[ValidationIssue] = []
    limits = definition.limits

    executable = [
        node for node in definition.nodes if node.type not in {NodeType.TRIGGER, NodeType.END}
    ]
    if limits.max_node_executions < len(definition.nodes):
        issues.append(
            ValidationIssue(
                "limit_below_graph_size",
                (
                    f"maxNodeExecutions ({limits.max_node_executions}) is lower than the "
                    f"number of nodes ({len(definition.nodes)}), so the run cannot finish."
                ),
                details={
                    "maxNodeExecutions": limits.max_node_executions,
                    "nodeCount": len(definition.nodes),
                },
            )
        )

    if executable and limits.max_run_seconds < 30:
        issues.append(
            ValidationIssue(
                "run_deadline_very_short",
                "maxRunSeconds is under 30 seconds, which is unlikely to fit an agent turn.",
                severity="warning",
                details={"maxRunSeconds": limits.max_run_seconds},
            )
        )

    return issues


def _check_reachability(
    definition: WorkflowDefinition, graph: GraphAnalysis
) -> list[ValidationIssue]:
    if definition.trigger is None:
        return []
    return [
        ValidationIssue(
            "unreachable_node",
            f"Node '{node.id}' cannot be reached from the trigger.",
            node_id=node.id,
        )
        for node in definition.nodes
        if node.id not in graph.reachable
    ]


def _check_terminal_paths(
    definition: WorkflowDefinition, graph: GraphAnalysis
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []

    if not graph.terminal_nodes:
        return [
            ValidationIssue(
                "missing_terminal_node",
                "A workflow needs at least one end node so a branch can complete.",
            )
        ]

    trigger = definition.trigger
    if trigger is not None and trigger.id not in graph.reaches_terminal:
        issues.append(
            ValidationIssue(
                "no_terminal_path",
                "No end node is reachable from the trigger.",
                node_id=trigger.id,
            )
        )

    issues.extend(
        ValidationIssue(
            "branch_cannot_terminate",
            f"Node '{node.id}' is reachable but no end node can be reached from it.",
            node_id=node.id,
        )
        for node in definition.nodes
        if node.id in graph.reachable and node.id not in graph.reaches_terminal
    )

    return issues


def _check_loops(definition: WorkflowDefinition, graph: GraphAnalysis) -> list[ValidationIssue]:
    """Cycles are allowed only as explicitly bounded feedback loops."""
    issues: list[ValidationIssue] = []

    for loop in graph.loops:
        members = ", ".join(sorted(loop.nodes))
        internal = [
            edge
            for edge in definition.edges
            if edge.source in loop.nodes and edge.target in loop.nodes
        ]
        bounds = {edge.id: edge.loop.max_iterations for edge in internal if edge.loop}

        if not bounds:
            message = (
                f"The cycle through {members} has no iteration bound. Mark the "
                "feedback edge with a maxIterations value."
            )
            details = {"loopKey": loop.key, "nodes": sorted(loop.nodes)}
            if loop.feedback_edge_ids:
                issues.extend(
                    ValidationIssue("loop_without_bound", message, edge_id=edge_id, details=details)
                    for edge_id in sorted(loop.feedback_edge_ids)
                )
            else:  # pragma: no cover - a cycle always has a feedback edge
                issues.append(ValidationIssue("loop_without_bound", message, details=details))
        elif len(set(bounds.values())) > 1:
            issues.extend(
                ValidationIssue(
                    "loop_bounds_disagree",
                    (
                        f"Edges in the cycle through {members} declare different "
                        f"maxIterations values ({sorted(set(bounds.values()))})."
                    ),
                    edge_id=edge_id,
                    details={"loopKey": loop.key},
                )
                for edge_id in sorted(bounds)
            )

        if loop.max_iterations is not None and loop.max_iterations > MAX_LOOP_ITERATIONS:
            issues.append(  # pragma: no cover - the model already caps this
                ValidationIssue(
                    "loop_bound_too_high",
                    f"maxIterations may not exceed {MAX_LOOP_ITERATIONS}.",
                    details={"loopKey": loop.key, "maxIterations": loop.max_iterations},
                )
            )

        if not loop.exit_edge_ids:
            issues.append(
                ValidationIssue(
                    "loop_without_exit",
                    (
                        f"The cycle through {members} has no edge leaving it, so the run "
                        "can only stop by hitting the iteration limit."
                    ),
                    details={"loopKey": loop.key, "nodes": sorted(loop.nodes)},
                )
            )

        unconditional_feedback = [
            edge
            for edge in internal
            if edge.id in loop.feedback_edge_ids and isinstance(edge.condition, AlwaysCondition)
        ]
        issues.extend(
            ValidationIssue(
                "loop_feedback_unconditional",
                (
                    f"Feedback edge '{edge.id}' is unconditional, so the cycle through "
                    f"{members} always repeats. Give it a condition."
                ),
                edge_id=edge.id,
                details={"loopKey": loop.key},
            )
            for edge in unconditional_feedback
        )

    return issues


__all__ = [
    "AgentLookup",
    "Severity",
    "ValidationIssue",
    "ValidationReport",
    "validate_definition",
]
