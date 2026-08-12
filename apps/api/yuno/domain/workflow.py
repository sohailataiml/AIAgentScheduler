"""Versioned workflow graph contract.

This module owns the `definition_json` shape from ARCHITECTURE.md section 7 and
nothing else: parsing, node/edge configuration, and deterministic edge condition
evaluation. Graph *analysis* lives in `workflow_graph`, and the publish-time
rules live in `workflow_validation`.

```json
{
  "schemaVersion": 1,
  "nodes": [{"id": "start", "type": "trigger", "config": {}}],
  "edges": [{"id": "e1", "source": "start", "target": "research",
             "condition": {"type": "always"}}],
  "limits": {"maxNodeExecutions": 50, "maxRunSeconds": 900}
}
```
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from yuno.domain.enums import NodeType
from yuno.domain.policies import StrictModel

SCHEMA_VERSION = 1

NODE_KEY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
EDGE_KEY_PATTERN = NODE_KEY_PATTERN

# Platform ceilings. A definition may ask for less, never more.
MAX_NODES = 60
MAX_EDGES = 120
MAX_NODE_EXECUTIONS_CEILING = 500
MAX_RUN_SECONDS_CEILING = 3_600
DEFAULT_MAX_ITERATIONS = 3
MAX_LOOP_ITERATIONS = 10

NodeKey = Annotated[str, Field(min_length=1, max_length=64, pattern=NODE_KEY_PATTERN.pattern)]
EdgeKey = Annotated[str, Field(min_length=1, max_length=64, pattern=EDGE_KEY_PATTERN.pattern)]


# --- edge conditions ------------------------------------------------------

ConditionOperator = Literal[
    "eq",
    "ne",
    "gt",
    "gte",
    "lt",
    "lte",
    "contains",
    "not_contains",
    "matches",
    "exists",
    "not_exists",
]

_NUMERIC_OPERATORS = frozenset({"gt", "gte", "lt", "lte"})


class AlwaysCondition(StrictModel):
    """Traverse unconditionally."""

    type: Literal["always"] = "always"


class OtherwiseCondition(StrictModel):
    """Traverse only when no sibling edge of the same router matched.

    A router may declare at most one of these; it is the default branch.
    """

    type: Literal["otherwise"] = "otherwise"


class ExpressionCondition(StrictModel):
    """Compare a value from the routing context against a literal.

    `path` is a restricted JSON path (`$.a.b[0].c`) so evaluation stays
    deterministic and side-effect free - no expression language, no eval.
    """

    type: Literal["expression"] = "expression"
    path: str = Field(min_length=1, max_length=200, examples=["$.output.data.decision"])
    operator: ConditionOperator = "eq"
    value: Any = None

    @model_validator(mode="after")
    def _check_shape(self) -> ExpressionCondition:
        if not self.path.startswith("$"):
            raise ValueError("path must start with '$'")
        for segment in _split_path(self.path):
            if segment == "":
                raise ValueError(f"'{self.path}' contains an empty path segment")
        if self.operator == "matches":
            if not isinstance(self.value, str):
                raise ValueError("the 'matches' operator requires a string pattern")
            try:
                re.compile(self.value)
            except re.error as exc:
                raise ValueError(
                    f"'{self.value}' is not a valid regular expression: {exc}"
                ) from exc
        if self.operator in _NUMERIC_OPERATORS and not isinstance(self.value, int | float):
            raise ValueError(f"the '{self.operator}' operator requires a numeric value")
        if self.operator in {"exists", "not_exists"} and self.value is not None:
            raise ValueError(f"the '{self.operator}' operator takes no value")
        return self


EdgeCondition = Annotated[
    AlwaysCondition | OtherwiseCondition | ExpressionCondition,
    Field(discriminator="type"),
]


# --- node configuration ---------------------------------------------------


class TriggerConfig(StrictModel):
    """Entry point. The run input becomes this node's output."""


class AgentConfig(StrictModel):
    agent_id: str = Field(min_length=1, max_length=64)
    timeout_seconds: int | None = Field(default=None, ge=5, le=900)
    max_attempts: int | None = Field(default=None, ge=1, le=10)
    input_template: str = Field(
        default="",
        max_length=4_000,
        description=(
            "Optional template for the turn input. `{input}` is the run input and "
            "`{<nodeKey>}` is that node's output text. Empty means: use the "
            "upstream output, falling back to the run input."
        ),
    )
    on_failure: Literal["fail_run", "continue"] = "fail_run"


class RouterConfig(StrictModel):
    """Routing is expressed by the conditions on this node's outgoing edges."""

    mode: Literal["first_match", "all_matches"] = "first_match"


class MergeConfig(StrictModel):
    """Waits for all active inbound branches, then combines outputs by source key."""

    sources: list[NodeKey] = Field(default_factory=list, max_length=16)
    strategy: Literal["by_source_key"] = "by_source_key"


class TelegramOutputConfig(StrictModel):
    """Records a pending channel delivery.

    Milestone 2 persists the outbound payload durably and emits an event; the
    Telegram Bot API call itself belongs to the Telegram milestone.
    """

    chat_source: Literal["trigger", "static"] = "trigger"
    chat_id: str = Field(default="", max_length=64)

    @model_validator(mode="after")
    def _static_needs_a_chat_id(self) -> TelegramOutputConfig:
        if self.chat_source == "static" and not self.chat_id:
            raise ValueError("chatSource 'static' requires a chatId")
        return self


class EndConfig(StrictModel):
    """Marks a branch complete."""


NODE_CONFIG_TYPES: dict[NodeType, type[StrictModel]] = {
    NodeType.TRIGGER: TriggerConfig,
    NodeType.AGENT: AgentConfig,
    NodeType.ROUTER: RouterConfig,
    NodeType.MERGE: MergeConfig,
    NodeType.TELEGRAM_OUTPUT: TelegramOutputConfig,
    NodeType.END: EndConfig,
}

TERMINAL_NODE_TYPES = frozenset({NodeType.END})
"""Node types that end a branch. A graph must be able to reach one."""


# --- graph elements -------------------------------------------------------


class WorkflowNode(StrictModel):
    id: NodeKey
    type: NodeType
    config: dict[str, Any] = Field(default_factory=dict)
    # Canvas coordinates. Carried through publish so a published version can be
    # reopened and rendered exactly as it was drawn.
    position: dict[str, float] = Field(default_factory=dict)
    label: str = Field(default="", max_length=80)

    def typed_config(self) -> StrictModel:
        """Parse `config` against the schema for this node type."""
        return NODE_CONFIG_TYPES[self.type].model_validate(self.config)


class LoopBound(StrictModel):
    """Declares this edge as a bounded feedback edge."""

    max_iterations: int = Field(default=DEFAULT_MAX_ITERATIONS, ge=1, le=MAX_LOOP_ITERATIONS)


class WorkflowEdge(StrictModel):
    id: EdgeKey
    source: NodeKey
    target: NodeKey
    condition: EdgeCondition = Field(default_factory=AlwaysCondition)
    loop: LoopBound | None = None
    label: str = Field(default="", max_length=80)


class WorkflowLimits(StrictModel):
    max_node_executions: int = Field(default=50, ge=1, le=MAX_NODE_EXECUTIONS_CEILING)
    max_run_seconds: int = Field(default=900, ge=10, le=MAX_RUN_SECONDS_CEILING)


class WorkflowDefinition(StrictModel):
    """A complete graph. Drafts may be invalid; only published versions run."""

    schema_version: Literal[1] = 1
    nodes: list[WorkflowNode] = Field(default_factory=list, max_length=MAX_NODES)
    edges: list[WorkflowEdge] = Field(default_factory=list, max_length=MAX_EDGES)
    limits: WorkflowLimits = Field(default_factory=WorkflowLimits)

    def node(self, key: str) -> WorkflowNode | None:
        return next((node for node in self.nodes if node.id == key), None)

    def edge(self, key: str) -> WorkflowEdge | None:
        return next((edge for edge in self.edges if edge.id == key), None)

    def outgoing(self, key: str) -> list[WorkflowEdge]:
        return [edge for edge in self.edges if edge.source == key]

    def incoming(self, key: str) -> list[WorkflowEdge]:
        return [edge for edge in self.edges if edge.target == key]

    def nodes_of_type(self, node_type: NodeType) -> list[WorkflowNode]:
        return [node for node in self.nodes if node.type is node_type]

    @property
    def trigger(self) -> WorkflowNode | None:
        triggers = self.nodes_of_type(NodeType.TRIGGER)
        return triggers[0] if len(triggers) == 1 else None


EMPTY_DEFINITION = WorkflowDefinition()


# --- condition evaluation -------------------------------------------------


def resolve_path(path: str, context: dict[str, Any]) -> tuple[bool, Any]:
    """Resolve a restricted JSON path. Returns `(found, value)`.

    Supports `$.key`, `$.key.nested`, and `$.list[0]`. Anything else simply does
    not resolve - a router must never raise on unexpected agent output.
    """
    current: Any = context
    for segment in _split_path(path):
        key, indexes = _parse_segment(segment)
        if key:
            if not isinstance(current, dict) or key not in current:
                return False, None
            current = current[key]
        for index in indexes:
            if not isinstance(current, list) or index >= len(current):
                return False, None
            current = current[index]
    return True, current


def evaluate_condition(condition: StrictModel, context: dict[str, Any]) -> bool:
    """Deterministically evaluate one edge condition.

    `otherwise` never matches directly: the router resolves it after seeing that
    no sibling matched.
    """
    if isinstance(condition, AlwaysCondition):
        return True
    if isinstance(condition, OtherwiseCondition):
        return False
    if not isinstance(condition, ExpressionCondition):  # pragma: no cover - closed union
        return False

    found, actual = resolve_path(condition.path, context)
    operator = condition.operator

    if operator == "exists":
        return found
    if operator == "not_exists":
        return not found
    if not found:
        return False

    return _compare(operator, actual, condition.value)


def _compare(operator: str, actual: Any, expected: Any) -> bool:
    if operator == "eq":
        return bool(_coerce(actual) == _coerce(expected))
    if operator == "ne":
        return bool(_coerce(actual) != _coerce(expected))
    if operator in _NUMERIC_OPERATORS:
        if not isinstance(actual, int | float) or isinstance(actual, bool):
            return False
        left = float(actual)
        right = float(expected)
        if operator == "gt":
            return left > right
        if operator == "gte":
            return left >= right
        if operator == "lt":
            return left < right
        return left <= right
    if operator in {"contains", "not_contains"}:
        contained = _contains(actual, expected)
        return contained if operator == "contains" else not contained
    if operator == "matches":
        return isinstance(actual, str) and re.search(str(expected), actual) is not None
    return False  # pragma: no cover - operator union is closed


def _contains(actual: Any, expected: Any) -> bool:
    if isinstance(actual, str):
        return str(expected).lower() in actual.lower()
    if isinstance(actual, list | tuple):
        return any(_coerce(item) == _coerce(expected) for item in actual)
    if isinstance(actual, dict):
        return expected in actual
    return False


def _coerce(value: Any) -> Any:
    """Case-insensitive string comparison; everything else compares as-is."""
    return value.lower() if isinstance(value, str) else value


def _split_path(path: str) -> list[str]:
    body = path[1:] if path.startswith("$") else path
    body = body[1:] if body.startswith(".") else body
    return body.split(".") if body else []


def _parse_segment(segment: str) -> tuple[str, list[int]]:
    """Split `items[0][1]` into `("items", [0, 1])`."""
    key = segment
    indexes: list[int] = []
    while key.endswith("]") and "[" in key:
        head, _, raw = key.rpartition("[")
        try:
            indexes.insert(0, int(raw[:-1]))
        except ValueError:
            return segment, []
        key = head
    return key, indexes


__all__ = [
    "DEFAULT_MAX_ITERATIONS",
    "EMPTY_DEFINITION",
    "MAX_EDGES",
    "MAX_LOOP_ITERATIONS",
    "MAX_NODES",
    "MAX_NODE_EXECUTIONS_CEILING",
    "MAX_RUN_SECONDS_CEILING",
    "NODE_CONFIG_TYPES",
    "SCHEMA_VERSION",
    "TERMINAL_NODE_TYPES",
    "AgentConfig",
    "AlwaysCondition",
    "EdgeCondition",
    "EndConfig",
    "ExpressionCondition",
    "LoopBound",
    "MergeConfig",
    "OtherwiseCondition",
    "RouterConfig",
    "TelegramOutputConfig",
    "TriggerConfig",
    "WorkflowDefinition",
    "WorkflowEdge",
    "WorkflowLimits",
    "WorkflowNode",
    "evaluate_condition",
    "resolve_path",
]
