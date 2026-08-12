"""Ready-to-run workflow templates.

Pure data: the agents a template needs and the graph that connects them. No
database, no service, no I/O - which is what lets every template's graph be
validated by the ordinary publish-time validator in a unit test rather than
discovered to be broken by an evaluator.

Every template is complete. The personas are the prompts the agents actually
run with, the tool allowlists are the tools those personas need, and the
guardrails are set to values that mean something for that kind of work. A
template that installs a graph of empty agents would be worse than no template
at all: it looks finished and then produces nothing.

A note on the loops. `research-pipeline` and `development-pipeline` both contain
a bounded revision cycle, because a reviewer that cannot send work back is not a
reviewer. The `[[revise-until:1]]` marker in a reviewer's input template is
understood by the deterministic fake runtime, which rejects the first draft and
approves the second - so the loop is demonstrable without credentials, and with a
real runtime the same edge carries a real rejection.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

REJECT_CONDITION: dict[str, Any] = {
    "type": "expression",
    "path": "$.output.data.decision",
    "operator": "eq",
    "value": "reject",
}
OTHERWISE: dict[str, Any] = {"type": "otherwise"}


@dataclass(frozen=True, slots=True)
class TemplateAgent:
    """One agent a template needs, as an `AgentCreate` payload."""

    slug: str
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class WorkflowTemplate:
    """A complete, runnable example."""

    slug: str
    name: str
    summary: str
    description: str
    category: str
    agents: tuple[TemplateAgent, ...]
    build: Any
    """`(agent_ids: dict[str, str]) -> definition`."""
    highlights: tuple[str, ...] = field(default_factory=tuple)
    """What this template demonstrates, for the console's template card."""


def _agent(
    slug: str,
    name: str,
    description: str,
    persona: str,
    *,
    temperature: float = 0.3,
    tools: list[str] | None = None,
    max_calls: int = 3,
    max_output_chars: int = 8000,
    recipients: list[str] | None = None,
    memory_items: int = 8,
    guardrails: dict[str, Any] | None = None,
) -> TemplateAgent:
    return TemplateAgent(
        slug=slug,
        payload={
            "slug": slug,
            "name": name,
            "description": description,
            "persona": {
                "personaPrompt": persona,
                "model": "default",
                "temperature": temperature,
            },
            "runtime": {"timeoutSeconds": 120, "maxAttempts": 3},
            "tools": {"allowed": tools or [], "maxCallsPerTurn": max_calls},
            "memory": {
                "enabled": True,
                "maxItems": memory_items,
                "maxChars": 3000,
                "conversationWindow": 8,
            },
            "guardrails": {
                "maxOutputChars": max_output_chars,
                **({"allowedMessageRecipients": recipients} if recipients else {}),
                **(guardrails or {}),
            },
        },
    )


def _node(
    node_id: str, node_type: str, label: str, x: int, y: int, config: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "id": node_id,
        "type": node_type,
        "label": label,
        "position": {"x": x, "y": y},
        "config": config or {},
    }


# --- Research pipeline ----------------------------------------------------

RESEARCH_AGENTS = (
    _agent(
        "research-analyst",
        "Research Analyst",
        "Gathers concrete, checkable facts on a question.",
        (
            "You are a research analyst. Given a question, produce a short list of "
            "concrete findings. Each finding is one sentence and states something "
            "checkable. Mark anything you are unsure of as UNCERTAIN rather than "
            "smoothing it over. Never invent a source, a number, or a date. If the "
            "question is too vague to research, say what is missing instead of "
            "guessing."
        ),
        temperature=0.1,
        tools=["memory_search", "current_time", "calculator"],
        recipients=["technical-writer"],
    ),
    _agent(
        "technical-writer",
        "Technical Writer",
        "Turns findings into a clear, structured answer.",
        (
            "You turn research findings into a clear answer of at most six "
            "sentences. Lead with the answer, then the reasoning. Use plain, "
            "concrete language and keep every UNCERTAIN marker the analyst gave "
            "you - never present an uncertain finding as settled."
        ),
        temperature=0.4,
        max_output_chars=6000,
    ),
    _agent(
        "editorial-reviewer",
        "Editorial Reviewer",
        "Approves the draft or sends it back with specific changes.",
        (
            "You review a draft against its brief. Approve it only if it answers "
            "the question, is under six sentences, and keeps every uncertainty "
            "the research marked. Otherwise reject it and give a numbered list of "
            "specific changes - never a vague 'needs improvement'."
        ),
        temperature=0.2,
        max_output_chars=4000,
    ),
)


def research_pipeline(agents: dict[str, str]) -> dict[str, Any]:
    """Research -> write -> review, with one bounded revision cycle."""
    return {
        "schemaVersion": 1,
        "nodes": [
            _node("start", "trigger", "Question", 40, 220),
            _node(
                "research",
                "agent",
                "Research Analyst",
                280,
                220,
                {
                    "agentId": agents["research-analyst"],
                    "inputTemplate": "Research this question (attempt {iteration}): {input}",
                },
            ),
            _node(
                "write",
                "agent",
                "Technical Writer",
                540,
                220,
                {
                    "agentId": agents["technical-writer"],
                    "inputTemplate": (
                        "Question: {input}\n\nFindings:\n{research}\n\nWrite the answer."
                    ),
                },
            ),
            _node(
                "review",
                "agent",
                "Editorial Reviewer",
                800,
                220,
                {
                    "agentId": agents["editorial-reviewer"],
                    "inputTemplate": (
                        "[[revise-until:1]] iteration={iteration}\n"
                        "Brief: {input}\n\nDraft:\n{write}\n\n"
                        "Approve, or reject with numbered changes."
                    ),
                },
            ),
            _node("decide", "router", "Approved?", 1060, 220),
            _node("reply", "telegram_output", "Send answer", 1320, 140, {"chatSource": "trigger"}),
            _node("done", "end", "Done", 1580, 140),
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "research"},
            {"id": "e2", "source": "research", "target": "write"},
            {"id": "e3", "source": "write", "target": "review"},
            {"id": "e4", "source": "review", "target": "decide"},
            {
                "id": "e5",
                "source": "decide",
                "target": "research",
                "label": "needs work",
                "condition": REJECT_CONDITION,
                "loop": {"maxIterations": 3},
            },
            {
                "id": "e6",
                "source": "decide",
                "target": "reply",
                "label": "approved",
                "condition": OTHERWISE,
            },
            {"id": "e7", "source": "reply", "target": "done"},
        ],
        "limits": {"maxNodeExecutions": 40, "maxRunSeconds": 600},
    }


# --- Development pipeline -------------------------------------------------

DEVELOPMENT_AGENTS = (
    _agent(
        "planner",
        "Planner",
        "Breaks a change request into an ordered, testable plan.",
        (
            "You break a software change request into an ordered plan. Each step "
            "is one sentence, names the file or component it touches, and can be "
            "verified on its own. State the assumptions you are making. If the "
            "request is ambiguous in a way that changes the plan, say so as the "
            "first line rather than picking silently."
        ),
        temperature=0.2,
        tools=["memory_search"],
        recipients=["implementer"],
    ),
    _agent(
        "implementer",
        "Implementer",
        "Writes the change described by the plan.",
        (
            "You implement a plan step by step. Produce the code and a one-line "
            "note per step saying what you did. Match the conventions already in "
            "the surrounding code rather than importing your own. If a step turns "
            "out to be impossible as written, stop and say which step and why - do "
            "not quietly substitute something else."
        ),
        temperature=0.2,
        tools=["memory_search", "calculator"],
        max_output_chars=12000,
    ),
    _agent(
        "code-reviewer",
        "Code Reviewer",
        "Approves the change or returns specific, actionable findings.",
        (
            "You review a change against its plan. Report only defects you can "
            "point at: a wrong behaviour, an unhandled case, a missing test, a "
            "security problem. For each, give the location and what would go "
            "wrong. Approve when there is nothing of that kind left - style "
            "preferences are not defects."
        ),
        temperature=0.1,
        max_output_chars=8000,
    ),
)


def development_pipeline(agents: dict[str, str]) -> dict[str, Any]:
    """Plan -> implement -> review, looping back on rejection."""
    return {
        "schemaVersion": 1,
        "nodes": [
            _node("start", "trigger", "Change request", 40, 220),
            _node(
                "plan",
                "agent",
                "Planner",
                280,
                220,
                {
                    "agentId": agents["planner"],
                    "inputTemplate": "Plan this change (attempt {iteration}): {input}",
                },
            ),
            _node(
                "implement",
                "agent",
                "Implementer",
                540,
                220,
                {
                    "agentId": agents["implementer"],
                    "inputTemplate": "Request: {input}\n\nPlan:\n{plan}\n\nImplement it.",
                },
            ),
            _node(
                "review",
                "agent",
                "Code Reviewer",
                800,
                220,
                {
                    "agentId": agents["code-reviewer"],
                    "inputTemplate": (
                        "[[revise-until:1]] iteration={iteration}\n"
                        "Plan:\n{plan}\n\nChange:\n{implement}\n\n"
                        "Approve or reject with findings."
                    ),
                },
            ),
            _node("gate", "router", "Review gate", 1060, 220),
            _node("ship", "telegram_output", "Report", 1320, 140, {"chatSource": "trigger"}),
            _node("done", "end", "Done", 1580, 140),
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "plan"},
            {"id": "e2", "source": "plan", "target": "implement"},
            {"id": "e3", "source": "implement", "target": "review"},
            {"id": "e4", "source": "review", "target": "gate"},
            {
                "id": "e5",
                "source": "gate",
                # Back to the implementer, not the planner: a review finding is
                # usually an implementation defect, and re-planning would throw
                # away work that was correct.
                "target": "implement",
                "label": "changes requested",
                "condition": REJECT_CONDITION,
                "loop": {"maxIterations": 3},
            },
            {
                "id": "e6",
                "source": "gate",
                "target": "ship",
                "label": "approved",
                "condition": OTHERWISE,
            },
            {"id": "e7", "source": "ship", "target": "done"},
        ],
        "limits": {"maxNodeExecutions": 40, "maxRunSeconds": 900},
    }


# --- Customer support -----------------------------------------------------

SUPPORT_AGENTS = (
    _agent(
        "support-triage",
        "Support Triage",
        "Classifies an incoming request and decides where it goes.",
        (
            "You triage a customer message. State the category (question, bug, "
            "billing, or other), the urgency (low, normal, high), and one "
            "sentence of reasoning. Never promise the customer anything - you are "
            "sorting, not answering."
        ),
        temperature=0.1,
        tools=["memory_search", "current_time"],
        recipients=["support-responder"],
    ),
    _agent(
        "support-responder",
        "Support Responder",
        "Writes the reply the customer receives.",
        (
            "You write the reply a customer receives. Be warm, specific, and "
            "brief. Answer what was asked; if you cannot, say what you are doing "
            "about it and by when. Never invent an account detail, a refund, or a "
            "delivery date. End with one clear next step."
        ),
        temperature=0.5,
        max_output_chars=4000,
        # A customer reply is the likeliest place for something to escape, so
        # this is a real pattern rather than a placeholder: a card-shaped number
        # is redacted by policy, not by the persona asking nicely.
        guardrails={
            "prohibitedOutputPatterns": [r"\b\d{4}[ -]?\d{4}[ -]?\d{4}[ -]?\d{4}\b"],
            "onProhibitedOutput": "redact",
        },
    ),
)


def customer_support(agents: dict[str, str]) -> dict[str, Any]:
    """Triage then respond, with the reply going back to the chat it came from."""
    return {
        "schemaVersion": 1,
        "nodes": [
            _node("start", "trigger", "Customer message", 40, 200),
            _node(
                "triage",
                "agent",
                "Triage",
                300,
                200,
                {
                    "agentId": agents["support-triage"],
                    "inputTemplate": "Triage this customer message: {input}",
                },
            ),
            _node(
                "respond",
                "agent",
                "Responder",
                560,
                200,
                {
                    "agentId": agents["support-responder"],
                    "inputTemplate": (
                        "Customer said: {input}\n\nTriage: {triage}\n\nWrite the reply."
                    ),
                },
            ),
            _node("reply", "telegram_output", "Reply", 820, 200, {"chatSource": "trigger"}),
            _node("done", "end", "Done", 1080, 200),
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "triage"},
            {"id": "e2", "source": "triage", "target": "respond"},
            {"id": "e3", "source": "respond", "target": "reply"},
            {"id": "e4", "source": "reply", "target": "done"},
        ],
        "limits": {"maxNodeExecutions": 16, "maxRunSeconds": 300},
    }


# --- Incident response ----------------------------------------------------

INCIDENT_AGENTS = (
    _agent(
        "incident-assessor",
        "Incident Assessor",
        "Establishes severity and blast radius from an alert.",
        (
            "You assess an incident report. State the severity (SEV1 to SEV3), "
            "what is affected, and what is not yet known. Distinguish what the "
            "report says from what you are inferring. Never downgrade a severity "
            "to make a situation look better."
        ),
        temperature=0.1,
        tools=["current_time", "memory_search"],
    ),
    _agent(
        "incident-mitigator",
        "Mitigation Lead",
        "Proposes the immediate mitigation.",
        (
            "You propose the immediate mitigation for an incident: the smallest "
            "action that stops the bleeding, what it costs, and how to reverse "
            "it. Separate mitigation from root-cause work - do not propose a fix "
            "that takes an afternoon when a rollback takes a minute."
        ),
        temperature=0.2,
        max_output_chars=6000,
    ),
    _agent(
        "incident-communicator",
        "Comms Lead",
        "Writes the update that goes out to everyone else.",
        (
            "You write the incident update other people read. State what is "
            "broken, who is affected, what is being done, and when the next "
            "update comes. No speculation about cause, no blame, no jargon."
        ),
        temperature=0.3,
        max_output_chars=4000,
    ),
)


def incident_response(agents: dict[str, str]) -> dict[str, Any]:
    """Assess once, then mitigate and communicate in parallel, then merge."""
    return {
        "schemaVersion": 1,
        "nodes": [
            _node("start", "trigger", "Alert", 40, 240),
            _node(
                "assess",
                "agent",
                "Assessor",
                280,
                240,
                {
                    "agentId": agents["incident-assessor"],
                    "inputTemplate": "Assess this incident: {input}",
                },
            ),
            _node(
                "mitigate",
                "agent",
                "Mitigation",
                540,
                120,
                {
                    "agentId": agents["incident-mitigator"],
                    "inputTemplate": "Assessment:\n{assess}\n\nPropose the mitigation.",
                },
            ),
            _node(
                "communicate",
                "agent",
                "Comms",
                540,
                360,
                {
                    "agentId": agents["incident-communicator"],
                    "inputTemplate": "Assessment:\n{assess}\n\nWrite the status update.",
                },
            ),
            # Mitigation and comms are independent of each other and both depend
            # only on the assessment, so they run at once and join here.
            _node(
                "combine",
                "merge",
                "Incident record",
                820,
                240,
                {"sources": ["mitigate", "communicate"]},
            ),
            _node("notify", "telegram_output", "Broadcast", 1080, 240, {"chatSource": "trigger"}),
            _node("done", "end", "Done", 1340, 240),
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "assess"},
            {"id": "e2", "source": "assess", "target": "mitigate"},
            {"id": "e3", "source": "assess", "target": "communicate"},
            {"id": "e4", "source": "mitigate", "target": "combine"},
            {"id": "e5", "source": "communicate", "target": "combine"},
            {"id": "e6", "source": "combine", "target": "notify"},
            {"id": "e7", "source": "notify", "target": "done"},
        ],
        "limits": {"maxNodeExecutions": 24, "maxRunSeconds": 600},
    }


TEMPLATES: tuple[WorkflowTemplate, ...] = (
    WorkflowTemplate(
        slug="research-pipeline",
        name="Research Pipeline",
        summary="Research, write, and review with a bounded revision loop.",
        description=(
            "An analyst gathers checkable findings, a writer turns them into an "
            "answer, and a reviewer either approves it or sends it back with "
            "specific changes. The rejection edge is bounded at three iterations, "
            "so a reviewer that never approves fails the run instead of looping."
        ),
        category="research",
        agents=RESEARCH_AGENTS,
        build=research_pipeline,
        highlights=(
            "Three agents with distinct personas and tool allowlists",
            "A bounded revision loop with a real exit condition",
            "Replies to the chat that started the run",
        ),
    ),
    WorkflowTemplate(
        slug="development-pipeline",
        name="Development Pipeline",
        summary="Plan, implement, and review a change, looping on rejection.",
        description=(
            "A planner decomposes the request, an implementer carries it out, and "
            "a reviewer reports defects. Rejections return to the implementer "
            "rather than the planner, so work that was already correct survives "
            "the revision."
        ),
        category="engineering",
        agents=DEVELOPMENT_AGENTS,
        build=development_pipeline,
        highlights=(
            "Review findings loop back to implementation, not to planning",
            "Larger output budget for the agent that writes code",
            "Bounded at three iterations",
        ),
    ),
    WorkflowTemplate(
        slug="customer-support",
        name="Customer Support",
        summary="Triage an incoming message, then answer it.",
        description=(
            "Triage classifies and prioritises; the responder writes the reply the "
            "customer sees. The responder carries an egress guardrail that redacts "
            "card-shaped numbers, so a leak is caught by policy rather than by the "
            "persona asking nicely."
        ),
        category="support",
        agents=SUPPORT_AGENTS,
        build=customer_support,
        highlights=(
            "An egress guardrail that redacts card numbers",
            "Shortest path from an inbound message to a reply",
            "Two agents, one durable conversation",
        ),
    ),
    WorkflowTemplate(
        slug="incident-response",
        name="Incident Response",
        summary="Assess, then mitigate and communicate in parallel.",
        description=(
            "One assessment feeds two independent branches - mitigation and "
            "communications - which run at the same time and join on a merge. The "
            "merge waits for both, keyed by source, so the combined record is the "
            "same whichever branch finishes first."
        ),
        category="operations",
        agents=INCIDENT_AGENTS,
        build=incident_response,
        highlights=(
            "Parallel branches joined by a deterministic merge",
            "Three agents with sharply different temperatures",
            "Broadcasts the combined record to the channel",
        ),
    ),
)

TEMPLATES_BY_SLUG: dict[str, WorkflowTemplate] = {item.slug: item for item in TEMPLATES}


__all__ = [
    "TEMPLATES",
    "TEMPLATES_BY_SLUG",
    "TemplateAgent",
    "WorkflowTemplate",
    "customer_support",
    "development_pipeline",
    "incident_response",
    "research_pipeline",
]
