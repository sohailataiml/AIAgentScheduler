"""Reusable workflow definitions for validation and execution tests."""

from __future__ import annotations

from typing import Any

from yuno.domain.workflow import WorkflowDefinition

AGENT_A = "00000000-0000-0000-0000-0000000000a1"
AGENT_B = "00000000-0000-0000-0000-0000000000b2"


def node(key: str, node_type: str, **config: Any) -> dict[str, Any]:
    return {"id": key, "type": node_type, "config": config}


def edge(
    key: str,
    source: str,
    target: str,
    condition: dict[str, Any] | None = None,
    loop: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"id": key, "source": source, "target": target}
    if condition is not None:
        payload["condition"] = condition
    if loop is not None:
        payload["loop"] = loop
    return payload


def build(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]], **limits: Any
) -> WorkflowDefinition:
    payload: dict[str, Any] = {"schemaVersion": 1, "nodes": nodes, "edges": edges}
    if limits:
        payload["limits"] = limits
    return WorkflowDefinition.model_validate(payload)


REJECT = {
    "type": "expression",
    "path": "$.output.data.decision",
    "operator": "eq",
    "value": "reject",
}
APPROVE = {"type": "otherwise"}


def linear() -> WorkflowDefinition:
    """trigger -> researcher -> writer -> end."""
    return build(
        [
            node("start", "trigger"),
            node("researcher", "agent", agentId=AGENT_A),
            node("writer", "agent", agentId=AGENT_B),
            node("done", "end"),
        ],
        [
            edge("e1", "start", "researcher"),
            edge("e2", "researcher", "writer"),
            edge("e3", "writer", "done"),
        ],
    )


def rejection_loop(max_iterations: int = 3) -> WorkflowDefinition:
    """trigger -> researcher -> writer -> review router -> {back to researcher | end}."""
    return build(
        [
            node("start", "trigger"),
            node("researcher", "agent", agentId=AGENT_A),
            node("writer", "agent", agentId=AGENT_B),
            node("review", "router"),
            node("done", "end"),
        ],
        [
            edge("e1", "start", "researcher"),
            edge("e2", "researcher", "writer"),
            edge("e3", "writer", "review"),
            edge(
                "e4",
                "review",
                "researcher",
                condition=REJECT,
                loop={"maxIterations": max_iterations},
            ),
            edge("e5", "review", "done", condition=APPROVE),
        ],
    )


def parallel_merge() -> WorkflowDefinition:
    """trigger fans out to two agents and joins on a merge before ending."""
    return build(
        [
            node("start", "trigger"),
            node("left", "agent", agentId=AGENT_A),
            node("right", "agent", agentId=AGENT_B),
            node("join", "merge", sources=["left", "right"]),
            node("done", "end"),
        ],
        [
            edge("e1", "start", "left"),
            edge("e2", "start", "right"),
            edge("e3", "left", "join"),
            edge("e4", "right", "join"),
            edge("e5", "join", "done"),
        ],
    )


__all__ = [
    "AGENT_A",
    "AGENT_B",
    "APPROVE",
    "REJECT",
    "build",
    "edge",
    "linear",
    "node",
    "parallel_merge",
    "rejection_loop",
]
