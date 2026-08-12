"""Node handlers.

One handler per node type. Only the agent handler talks to the runtime; the
rest are pure functions over the node's durable input, which is what lets the
executor settle them in a single short transaction.

Every handler returns a `NodeOutcome` with the same shape - `{"text", "data"}` -
so edge conditions can be written against any node's output without knowing
which kind produced it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from yuno.core.logging import get_logger
from yuno.domain.enums import NodeType
from yuno.domain.guardrails import GuardrailVerdict
from yuno.domain.workflow import (
    MergeConfig,
    TelegramOutputConfig,
    WorkflowDefinition,
)
from yuno.runtimes.base import RuntimeMemoryWrite, RuntimeMessageRequested

logger = get_logger("yuno.nodes")

MAX_MERGE_TEXT_CHARS = 20_000


@dataclass
class NodeOutcome:
    """The result of running one node execution."""

    text: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    memory_writes: list[RuntimeMemoryWrite] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0
    failure: tuple[str, str, bool] | None = None
    """(code, message, retryable)"""
    channel_output: ChannelOutputRequest | None = None
    message_requests: list[RuntimeMessageRequested] = field(default_factory=list)
    """Durable messages this turn asked to send. Written when the node settles."""
    guardrail_verdicts: list[GuardrailVerdict] = field(default_factory=list)
    """Guardrail outcomes to record when the node settles, in one transaction."""

    def as_output(self) -> dict[str, Any]:
        return {"text": self.text, "data": self.data}


@dataclass(frozen=True)
class ChannelOutputRequest:
    """An outbound message the executor should persist when the node settles."""

    channel: str
    destination: str
    body: str


def run_trigger(node_input: dict[str, Any]) -> NodeOutcome:
    """The entry point. The run input becomes the node's output verbatim."""
    text = str(node_input.get("input", ""))
    return NodeOutcome(
        text=text,
        data={"context": node_input.get("context", {}), "source": "trigger"},
    )


def run_router(node_input: dict[str, Any]) -> NodeOutcome:
    """Routers decide nothing themselves.

    The choice lives in the conditions on the outgoing edges, which the graph
    navigator evaluates against this output. Passing the upstream result
    through unchanged is what lets `$.output.data.decision` keep working after a
    router sits between two agents.
    """
    upstream = node_input.get("upstream", {})
    merged: dict[str, Any] = {}
    for value in upstream.values():
        if isinstance(value, dict):
            merged.update(value.get("data", {}) or {})

    return NodeOutcome(text=str(node_input.get("input", "")), data=merged)


def run_merge(
    node_input: dict[str, Any], definition: WorkflowDefinition, node_key: str
) -> NodeOutcome:
    """Combine every branch that fired, keyed by source node.

    Ordering is by source key rather than arrival time, so a merge produces the
    same output whichever branch happened to finish first.
    """
    node = definition.node(node_key)
    config = MergeConfig.model_validate(node.config) if node else MergeConfig()
    upstream: dict[str, Any] = node_input.get("upstream", {}) or {}

    branches = {key: value for key, value in sorted(upstream.items()) if isinstance(value, dict)}
    combined = "\n\n".join(
        f"[{key}] {value.get('text', '')}".strip()
        for key, value in branches.items()
        if str(value.get("text", "")).strip()
    )

    return NodeOutcome(
        text=combined[:MAX_MERGE_TEXT_CHARS],
        data={
            "strategy": config.strategy,
            "sources": sorted(branches),
            "branches": {key: value.get("data", {}) for key, value in branches.items()},
        },
    )


def run_telegram_output(
    node_input: dict[str, Any], definition: WorkflowDefinition, node_key: str
) -> NodeOutcome:
    """Record what would be sent, without calling Telegram.

    The Telegram milestone adds the delivery worker; persisting the payload now
    means the graph is genuinely complete and the demo can show the exact
    message a chat would receive.
    """
    node = definition.node(node_key)
    try:
        config = (
            TelegramOutputConfig.model_validate(node.config) if node else TelegramOutputConfig()
        )
    except Exception as exc:  # noqa: BLE001 - a bad config fails the node, not the worker
        return NodeOutcome(
            failure=("invalid_node_config", f"telegram_output config is invalid: {exc}", False)
        )

    body = str(node_input.get("input", "")).strip()
    if not body:
        return NodeOutcome(failure=("empty_channel_output", "There is no text to send.", False))

    destination = (
        config.chat_id
        if config.chat_source == "static"
        else str(node_input.get("context", {}).get("chatId", ""))
    )

    return NodeOutcome(
        text=body,
        data={
            "channel": "telegram",
            "destination": destination,
            "delivery": "pending",
        },
        channel_output=ChannelOutputRequest(channel="telegram", destination=destination, body=body),
    )


def run_end(node_input: dict[str, Any]) -> NodeOutcome:
    """Mark this branch complete and carry its final text onto the run."""
    return NodeOutcome(
        text=str(node_input.get("input", "")),
        data={"completed": True},
    )


def run_pure_node(
    node_type: NodeType,
    node_key: str,
    node_input: dict[str, Any],
    definition: WorkflowDefinition | None,
) -> NodeOutcome:
    """Dispatch every node type that does not call the runtime."""
    if node_type is NodeType.TRIGGER:
        return run_trigger(node_input)
    if node_type is NodeType.ROUTER:
        return run_router(node_input)
    if node_type is NodeType.MERGE:
        if definition is None:  # pragma: no cover - a merge only exists in a workflow
            return NodeOutcome(failure=("missing_definition", "No workflow definition.", False))
        return run_merge(node_input, definition, node_key)
    if node_type is NodeType.TELEGRAM_OUTPUT:
        if definition is None:  # pragma: no cover
            return NodeOutcome(failure=("missing_definition", "No workflow definition.", False))
        return run_telegram_output(node_input, definition, node_key)
    if node_type is NodeType.END:
        return run_end(node_input)

    return NodeOutcome(  # pragma: no cover - NodeType is a closed set
        failure=("unsupported_node_type", f"'{node_type}' cannot be executed.", False)
    )


PURE_NODE_TYPES = frozenset(
    {
        NodeType.TRIGGER,
        NodeType.ROUTER,
        NodeType.MERGE,
        NodeType.TELEGRAM_OUTPUT,
        NodeType.END,
    }
)
"""Node types settled without a runtime call, in one short transaction."""


def render_agent_input(node_input: dict[str, Any], template: str) -> str:
    """Build the text an agent turn receives.

    `{input}` is the original run input and `{<nodeKey>}` is that node's output,
    so a writer can be given both the brief and the researcher's findings. An
    empty template means: use whatever upstream produced.
    """
    if not template:
        return str(node_input.get("input", ""))

    upstream: dict[str, Any] = node_input.get("upstream", {}) or {}
    values: dict[str, str] = {
        "input": str(node_input.get("runInput", node_input.get("input", ""))),
        "iteration": str(node_input.get("iteration", 0)),
    }
    for key, value in upstream.items():
        if isinstance(value, dict):
            values[key] = str(value.get("text", ""))

    rendered = template
    for key, value in values.items():
        rendered = rendered.replace("{" + key + "}", value)
    return rendered


def run_node_id_for(node_key: str, iteration: int) -> str:
    """Stable label used in logs and events."""
    return f"{node_key}#{iteration}"


def channel_output_uuid(run_node_id: uuid.UUID) -> uuid.UUID:
    return run_node_id


__all__ = [
    "MAX_MERGE_TEXT_CHARS",
    "PURE_NODE_TYPES",
    "ChannelOutputRequest",
    "NodeOutcome",
    "render_agent_input",
    "run_end",
    "run_merge",
    "run_node_id_for",
    "run_pure_node",
    "run_router",
    "run_telegram_output",
    "run_trigger",
]
