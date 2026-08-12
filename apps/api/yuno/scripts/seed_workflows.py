"""Seeded workflow definitions.

Kept separate from the agent seed so the graphs stay readable. Both are built
against the agent slugs the seed creates, and both are published, so a fresh
`make seed` leaves a workspace you can run immediately.
"""

from __future__ import annotations

from typing import Any

RESEARCH_AND_WRITE = "research-and-write"
PARALLEL_BRIEF = "parallel-brief"

REJECT_CONDITION: dict[str, Any] = {
    "type": "expression",
    "path": "$.output.data.decision",
    "operator": "eq",
    "value": "reject",
}
APPROVE_CONDITION: dict[str, Any] = {"type": "otherwise"}


def research_and_write(researcher_id: str, writer_id: str) -> dict[str, Any]:
    """The primary demo: two agents plus one bounded revision cycle.

    The writer is handed `iteration={iteration}` and the `[[revise-until:1]]`
    directive, so the fake runtime rejects the first draft and approves the
    revision. The rejection travels back through a feedback edge bounded at
    three iterations, producing two immutable executions of each agent.
    """
    return {
        "schemaVersion": 1,
        "nodes": [
            {
                "id": "start",
                "type": "trigger",
                "label": "Request",
                "position": {"x": 40, "y": 200},
                "config": {},
            },
            {
                "id": "researcher",
                "type": "agent",
                "label": "Researcher",
                "position": {"x": 280, "y": 200},
                "config": {
                    "agentId": researcher_id,
                    "inputTemplate": "Research (iteration={iteration}): {input}",
                },
            },
            {
                "id": "writer",
                "type": "agent",
                "label": "Writer",
                "position": {"x": 540, "y": 200},
                "config": {
                    "agentId": writer_id,
                    "inputTemplate": (
                        "[[revise-until:1]] iteration={iteration} "
                        "Write the answer using: {researcher}"
                    ),
                },
            },
            {
                "id": "review",
                "type": "router",
                "label": "Review",
                "position": {"x": 800, "y": 200},
                "config": {},
            },
            {
                "id": "send",
                "type": "telegram_output",
                "label": "Reply",
                "position": {"x": 1040, "y": 120},
                "config": {"chatSource": "trigger"},
            },
            {
                "id": "done",
                "type": "end",
                "label": "Done",
                "position": {"x": 1280, "y": 120},
                "config": {},
            },
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "researcher"},
            {"id": "e2", "source": "researcher", "target": "writer"},
            {"id": "e3", "source": "writer", "target": "review"},
            {
                "id": "e4",
                "source": "review",
                "target": "researcher",
                "label": "needs revision",
                "condition": REJECT_CONDITION,
                "loop": {"maxIterations": 3},
            },
            {
                "id": "e5",
                "source": "review",
                "target": "send",
                "label": "approved",
                "condition": APPROVE_CONDITION,
            },
            {"id": "e6", "source": "send", "target": "done"},
        ],
        "limits": {"maxNodeExecutions": 40, "maxRunSeconds": 600},
    }


def parallel_brief(researcher_id: str, writer_id: str) -> dict[str, Any]:
    """A second graph showing parallel branches joining on a merge."""
    return {
        "schemaVersion": 1,
        "nodes": [
            {
                "id": "start",
                "type": "trigger",
                "label": "Request",
                "position": {"x": 40, "y": 220},
                "config": {},
            },
            {
                "id": "facts",
                "type": "agent",
                "label": "Facts",
                "position": {"x": 300, "y": 100},
                "config": {
                    "agentId": researcher_id,
                    "inputTemplate": "List the key facts about: {input}",
                },
            },
            {
                "id": "risks",
                "type": "agent",
                "label": "Risks",
                "position": {"x": 300, "y": 340},
                "config": {
                    "agentId": writer_id,
                    "inputTemplate": "List the risks and caveats about: {input}",
                },
            },
            {
                "id": "combine",
                "type": "merge",
                "label": "Combine",
                "position": {"x": 580, "y": 220},
                "config": {"sources": ["facts", "risks"]},
            },
            {
                "id": "done",
                "type": "end",
                "label": "Done",
                "position": {"x": 840, "y": 220},
                "config": {},
            },
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "facts"},
            {"id": "e2", "source": "start", "target": "risks"},
            {"id": "e3", "source": "facts", "target": "combine"},
            {"id": "e4", "source": "risks", "target": "combine"},
            {"id": "e5", "source": "combine", "target": "done"},
        ],
        "limits": {"maxNodeExecutions": 20, "maxRunSeconds": 300},
    }


SEEDED_WORKFLOWS: list[tuple[str, str, str, Any]] = [
    (
        RESEARCH_AND_WRITE,
        "Research and write",
        "Two agents with a bounded revision loop, ending in a channel reply.",
        research_and_write,
    ),
    (
        PARALLEL_BRIEF,
        "Parallel brief",
        "Two agents run in parallel and their outputs are merged by source.",
        parallel_brief,
    ),
]


__all__ = [
    "PARALLEL_BRIEF",
    "RESEARCH_AND_WRITE",
    "SEEDED_WORKFLOWS",
    "parallel_brief",
    "research_and_write",
]
