"""Static graph analysis.

The executor and the validator both need the same answers about a definition:
which edges close a cycle, which loop each node belongs to, what is reachable,
and which edges a merge must wait on. Computing that once, deterministically,
keeps publish-time validation and run-time execution in agreement - a graph can
never validate as safe and then behave differently when it runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property

from yuno.domain.workflow import (
    TERMINAL_NODE_TYPES,
    WorkflowDefinition,
    WorkflowEdge,
)


@dataclass(frozen=True)
class Loop:
    """One strongly connected component that contains a cycle."""

    key: str
    """Stable identifier derived from the member node keys."""
    nodes: frozenset[str]
    feedback_edge_ids: frozenset[str]
    """Edges inside the component that re-enter an already-visited node."""
    exit_edge_ids: frozenset[str]
    """Edges leaving the component. Without one, the loop cannot terminate."""
    max_iterations: int | None
    """`None` when no member edge declared a bound - a validation failure."""


class GraphAnalysis:
    """Derived facts about a definition. Cheap to build, safe to cache."""

    def __init__(self, definition: WorkflowDefinition) -> None:
        self.definition = definition
        self._node_keys = [node.id for node in definition.nodes]
        self._adjacency: dict[str, list[str]] = {key: [] for key in self._node_keys}
        for edge in definition.edges:
            if edge.source in self._adjacency and edge.target in self._adjacency:
                self._adjacency[edge.source].append(edge.target)

    # --- components -------------------------------------------------------

    @cached_property
    def components(self) -> list[frozenset[str]]:
        """Strongly connected components, via an iterative Tarjan.

        Iterative rather than recursive so a pathological graph cannot blow the
        Python stack on a request thread.
        """
        index_of: dict[str, int] = {}
        low_of: dict[str, int] = {}
        on_stack: set[str] = set()
        stack: list[str] = []
        result: list[frozenset[str]] = []
        counter = 0

        for root in self._node_keys:
            if root in index_of:
                continue

            work: list[tuple[str, int]] = [(root, 0)]
            while work:
                node, child_index = work[-1]

                if child_index == 0:
                    index_of[node] = low_of[node] = counter
                    counter += 1
                    stack.append(node)
                    on_stack.add(node)

                neighbours = self._adjacency.get(node, ())
                if child_index < len(neighbours):
                    work[-1] = (node, child_index + 1)
                    neighbour = neighbours[child_index]
                    if neighbour not in index_of:
                        work.append((neighbour, 0))
                    elif neighbour in on_stack:
                        low_of[node] = min(low_of[node], index_of[neighbour])
                    continue

                work.pop()
                if work:
                    parent = work[-1][0]
                    low_of[parent] = min(low_of[parent], low_of[node])

                if low_of[node] == index_of[node]:
                    member: list[str] = []
                    while True:
                        popped = stack.pop()
                        on_stack.discard(popped)
                        member.append(popped)
                        if popped == node:
                            break
                    result.append(frozenset(member))

        return result

    @cached_property
    def loops(self) -> list[Loop]:
        """Components that actually cycle, with their bounds and exits."""
        found: list[Loop] = []
        for component in self.components:
            internal = [
                edge
                for edge in self.definition.edges
                if edge.source in component and edge.target in component
            ]
            cycles = len(component) > 1 or any(edge.source == edge.target for edge in internal)
            if not cycles:
                continue

            feedback = self._feedback_edges(component, internal)
            exits = frozenset(
                edge.id
                for edge in self.definition.edges
                if edge.source in component and edge.target not in component
            )
            bounds = {edge.loop.max_iterations for edge in internal if edge.loop is not None}
            found.append(
                Loop(
                    key=loop_key(component),
                    nodes=component,
                    feedback_edge_ids=feedback,
                    exit_edge_ids=exits,
                    # Disagreeing bounds are a validation error; take the
                    # tightest so a mistake can never widen the ceiling.
                    max_iterations=min(bounds) if bounds else None,
                )
            )
        return sorted(found, key=lambda loop: loop.key)

    def _feedback_edges(
        self, component: frozenset[str], internal: list[WorkflowEdge]
    ) -> frozenset[str]:
        """Edges whose removal would make the component acyclic.

        Found by a deterministic depth-first search from the component's entry
        point: an edge to a node already on the current path closes a cycle.
        """
        entry = self._entry_node(component)
        order = {key: position for position, key in enumerate(sorted(component))}
        by_source: dict[str, list[WorkflowEdge]] = {key: [] for key in component}
        for edge in internal:
            by_source[edge.source].append(edge)
        for edges in by_source.values():
            edges.sort(key=lambda edge: (order[edge.target], edge.id))

        feedback: set[str] = set()
        visited: set[str] = set()
        on_path: set[str] = set()

        work: list[tuple[str, int]] = [(entry, 0)]
        visited.add(entry)
        on_path.add(entry)
        while work:
            node, child_index = work[-1]
            edges = by_source.get(node, [])
            if child_index >= len(edges):
                work.pop()
                on_path.discard(node)
                continue

            work[-1] = (node, child_index + 1)
            edge = edges[child_index]
            if edge.target in on_path:
                feedback.add(edge.id)
            elif edge.target not in visited:
                visited.add(edge.target)
                on_path.add(edge.target)
                work.append((edge.target, 0))

        # A component reachable only through an unvisited node still needs its
        # internal cycles bounded; treat any remaining internal edge into an
        # unvisited node as feedback.
        for edge in internal:
            if edge.target not in visited:
                feedback.add(edge.id)
        return frozenset(feedback)

    def _entry_node(self, component: frozenset[str]) -> str:
        """The member first reached from the trigger, else the lowest key."""
        for key in self.topological_order:
            if key in component:
                return key
        return min(component)

    # --- reachability -----------------------------------------------------

    @cached_property
    def reachable(self) -> frozenset[str]:
        """Nodes reachable from the trigger."""
        trigger = self.definition.trigger
        if trigger is None:
            return frozenset()

        seen = {trigger.id}
        queue = [trigger.id]
        while queue:
            node = queue.pop()
            for neighbour in self._adjacency.get(node, ()):
                if neighbour not in seen:
                    seen.add(neighbour)
                    queue.append(neighbour)
        return frozenset(seen)

    @cached_property
    def topological_order(self) -> list[str]:
        """Breadth-first order from the trigger, then any unreachable nodes.

        Not a strict topological sort (the graph may cycle); it is a stable
        traversal order used for deterministic tie-breaking.
        """
        trigger = self.definition.trigger
        order: list[str] = []
        seen: set[str] = set()

        queue = [trigger.id] if trigger else []
        if trigger:
            seen.add(trigger.id)
        while queue:
            node = queue.pop(0)
            order.append(node)
            for neighbour in self._adjacency.get(node, ()):
                if neighbour not in seen:
                    seen.add(neighbour)
                    queue.append(neighbour)

        order.extend(key for key in self._node_keys if key not in seen)
        return order

    @cached_property
    def terminal_nodes(self) -> frozenset[str]:
        return frozenset(
            node.id for node in self.definition.nodes if node.type in TERMINAL_NODE_TYPES
        )

    @cached_property
    def reaches_terminal(self) -> frozenset[str]:
        """Nodes from which some terminal node is reachable."""
        reverse: dict[str, list[str]] = {key: [] for key in self._node_keys}
        for edge in self.definition.edges:
            if edge.source in reverse and edge.target in reverse:
                reverse[edge.target].append(edge.source)

        seen = set(self.terminal_nodes)
        queue = list(seen)
        while queue:
            node = queue.pop()
            for predecessor in reverse.get(node, ()):
                if predecessor not in seen:
                    seen.add(predecessor)
                    queue.append(predecessor)
        return frozenset(seen)

    # --- executor helpers -------------------------------------------------

    @cached_property
    def loop_of_node(self) -> dict[str, Loop]:
        return {node: loop for loop in self.loops for node in loop.nodes}

    @cached_property
    def feedback_edge_ids(self) -> frozenset[str]:
        return frozenset(edge_id for loop in self.loops for edge_id in loop.feedback_edge_ids)

    def is_feedback(self, edge_id: str) -> bool:
        return edge_id in self.feedback_edge_ids

    def loop_for_edge(self, edge_id: str) -> Loop | None:
        for loop in self.loops:
            if edge_id in loop.feedback_edge_ids:
                return loop
        return None

    def join_edges(self, node_key: str) -> list[WorkflowEdge]:
        """Inbound edges a merge must wait on.

        Feedback edges are excluded: a merge inside a loop must not wait for the
        iteration that has not happened yet.
        """
        return [
            edge for edge in self.definition.incoming(node_key) if not self.is_feedback(edge.id)
        ]

    def iteration_scope(self, node_key: str) -> str:
        """The loop key whose counter drives this node's iteration number."""
        loop = self.loop_of_node.get(node_key)
        return loop.key if loop else ""


def loop_key(component: frozenset[str]) -> str:
    """Stable, human-readable identifier for a loop."""
    return "loop:" + "+".join(sorted(component))


@dataclass
class RoutingDecision:
    """Which outgoing edges fire, and which are dead."""

    taken: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def analyse(definition: WorkflowDefinition) -> GraphAnalysis:
    return GraphAnalysis(definition)


__all__ = ["GraphAnalysis", "Loop", "RoutingDecision", "analyse", "loop_key"]
