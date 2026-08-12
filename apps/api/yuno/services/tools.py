"""The platform tool registry.

Tools are a platform capability, not a runtime one. A runtime may *ask* for a
tool; only this module decides whether one exists, whether the agent is allowed
it, and what running it actually does. That separation is what stops a confused
or compromised runtime from widening its own reach: the allowlist and the
guardrail check both live outside it.

Every tool here is real. There is deliberately no stub that pretends to search
the web or call an API it cannot reach - a tool that fabricates results teaches
an agent to trust fabrications, and would make the whole tool path untestable.
What is offered is what the platform can genuinely do offline:

* `memory_search` reaches back into the agent's own durable memory;
* `current_time` answers the one question a language model reliably cannot;
* `calculator` evaluates arithmetic the model should not be guessing at.

Handlers open their own transaction. A tool must never run inside the caller's
settle transaction, because a slow tool would hold the node's row locks for its
whole duration.
"""

from __future__ import annotations

import ast
import operator
import uuid
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from yuno.core.logging import get_logger
from yuno.db.session import unit_of_work
from yuno.runtimes.base import ToolSpec

logger = get_logger("yuno.tools")

MAX_RESULT_CHARS = 4_000
MAX_EXPRESSION_CHARS = 200


@dataclass(frozen=True, slots=True)
class ToolInvocation:
    """One tool call plus the platform context it is allowed to see.

    A tool gets the identity of the turn that asked for it and nothing else - no
    session, no policy object, no run row. Anything it needs, it fetches itself.
    """

    arguments: dict[str, Any]
    agent_id: uuid.UUID | None
    workspace_id: uuid.UUID | None
    conversation_id: str = ""


ToolHandler = Callable[[ToolInvocation], Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """A tool the platform can actually run."""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)
    handler: ToolHandler | None = None

    def to_spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.name,
            description=self.description,
            parameters_schema=dict(self.parameters),
        )


_REGISTRY: dict[str, ToolDefinition] = {}


def register_tool(definition: ToolDefinition) -> None:
    _REGISTRY[definition.name] = definition


def registered_tools() -> list[str]:
    return sorted(_REGISTRY)


@contextmanager
def isolated_registry() -> Iterator[None]:
    """Restore the registry afterwards, so a test's tool cannot leak into the next.

    Mirrors `yuno.runtimes.registry.isolated_registry`; a global registry that
    tests append to is a global registry that makes test order matter.
    """
    original = dict(_REGISTRY)
    try:
        yield
    finally:
        _REGISTRY.clear()
        _REGISTRY.update(original)


def describe_tool(name: str) -> ToolSpec | None:
    """The spec for a tool, or None when nothing implements that name.

    An operator can put any string in an agent's allowlist. Returning None for
    an unimplemented one means it is silently *not offered*, rather than offered
    and then failing at call time - the model is never shown a capability the
    platform does not have.
    """
    definition = _REGISTRY.get(name)
    return definition.to_spec() if definition is not None else None


def describe_tools(names: Sequence[str]) -> tuple[ToolSpec, ...]:
    specs = (describe_tool(name) for name in names)
    return tuple(spec for spec in specs if spec is not None)


async def execute_tool(name: str, invocation: ToolInvocation) -> dict[str, Any]:
    """Run one registered tool. Raises `KeyError` when nothing implements it."""
    definition = _REGISTRY.get(name)
    if definition is None or definition.handler is None:
        raise KeyError(name)
    return await definition.handler(invocation)


# --- the tools ------------------------------------------------------------


async def _memory_search(invocation: ToolInvocation) -> dict[str, Any]:
    """Search the agent's own durable memory.

    This is the tool that proves the bridge: the runtime asks, and the platform
    answers out of its own database, without the runtime ever holding a session.
    """
    query = str(invocation.arguments.get("query", "")).strip()
    limit = _bounded_int(invocation.arguments.get("limit"), default=5, low=1, high=20)
    if not query:
        return {"matches": [], "note": "no query given"}
    if invocation.agent_id is None or invocation.workspace_id is None:
        return {"matches": [], "note": "this turn has no agent to search"}

    from yuno.db.repositories.memory import MemoryRepository

    async with unit_of_work() as session:
        rows, _total = await MemoryRepository(session).list_for_agent(
            invocation.workspace_id, invocation.agent_id, limit=200
        )
        needle = query.casefold()
        matches = [
            {"id": str(row.id), "kind": row.kind, "content": row.content[:500]}
            for row in rows
            if needle in row.content.casefold()
        ][:limit]

    return {"query": query, "matchCount": len(matches), "matches": matches}


async def _current_time(invocation: ToolInvocation) -> dict[str, Any]:
    """The current instant, in UTC and optionally in a named timezone."""
    now = datetime.now(UTC)
    result: dict[str, Any] = {"utc": now.isoformat(), "unix": int(now.timestamp())}

    requested = str(invocation.arguments.get("timezone", "")).strip()
    if requested:
        try:
            local = now.astimezone(ZoneInfo(requested))
        except (ZoneInfoNotFoundError, ValueError):
            result["error"] = f"'{requested}' is not a known IANA timezone"
        else:
            result["timezone"] = requested
            result["local"] = local.isoformat()
    return result


_BINARY_OPERATORS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPERATORS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
MAX_POWER = 64
"""Ceiling on exponents, so `9**9**9` cannot wedge the worker."""


def evaluate_expression(expression: str) -> float:
    """Evaluate arithmetic without `eval`.

    Walks a parsed AST and refuses every node that is not a number or one of the
    permitted operators, so there is no name, call, attribute, or comprehension
    for anything to hide in.
    """
    if len(expression) > MAX_EXPRESSION_CHARS:
        raise ValueError(f"expression exceeds {MAX_EXPRESSION_CHARS} characters")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as invalid:
        raise ValueError(f"not a valid expression: {invalid.msg}") from invalid
    return float(_evaluate_node(tree.body))


def _evaluate_node(node: ast.expr) -> Any:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, int | float):
            raise ValueError("only numbers are allowed")
        return node.value
    if isinstance(node, ast.BinOp):
        handler = _BINARY_OPERATORS.get(type(node.op))
        if handler is None:
            raise ValueError(f"operator {type(node.op).__name__} is not allowed")
        left, right = _evaluate_node(node.left), _evaluate_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > MAX_POWER:
            raise ValueError(f"exponent may not exceed {MAX_POWER}")
        if isinstance(node.op, ast.Div | ast.FloorDiv | ast.Mod) and right == 0:
            raise ValueError("division by zero")
        return handler(left, right)
    if isinstance(node, ast.UnaryOp):
        unary = _UNARY_OPERATORS.get(type(node.op))
        if unary is None:
            raise ValueError(f"operator {type(node.op).__name__} is not allowed")
        return unary(_evaluate_node(node.operand))
    raise ValueError(f"{type(node).__name__} is not allowed in an expression")


async def _calculator(invocation: ToolInvocation) -> dict[str, Any]:
    expression = str(invocation.arguments.get("expression", "")).strip()
    if not expression:
        return {"error": "no expression given"}
    try:
        value = evaluate_expression(expression)
    except (ValueError, OverflowError, ZeroDivisionError) as invalid:
        return {"expression": expression, "error": str(invalid)}
    return {"expression": expression, "result": value}


register_tool(
    ToolDefinition(
        name="memory_search",
        description="Search this agent's own stored memories for a phrase.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Text to look for."},
                "limit": {
                    "type": "integer",
                    "description": "Maximum matches to return (1-20).",
                },
            },
            "required": ["query"],
        },
        handler=_memory_search,
    )
)
register_tool(
    ToolDefinition(
        name="current_time",
        description="Get the current date and time, optionally in an IANA timezone.",
        parameters={
            "type": "object",
            "properties": {
                "timezone": {
                    "type": "string",
                    "description": "IANA name, for example 'Europe/Berlin'.",
                }
            },
        },
        handler=_current_time,
    )
)
register_tool(
    ToolDefinition(
        name="calculator",
        description="Evaluate an arithmetic expression exactly.",
        parameters={
            "type": "object",
            "properties": {
                "expression": {
                    "type": "string",
                    "description": "Arithmetic only, for example '(17 * 23) / 4'.",
                }
            },
            "required": ["expression"],
        },
        handler=_calculator,
    )
)


def _bounded_int(raw: Any, *, default: int, low: int, high: int) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


__all__ = [
    "MAX_EXPRESSION_CHARS",
    "MAX_RESULT_CHARS",
    "ToolDefinition",
    "ToolInvocation",
    "describe_tool",
    "describe_tools",
    "evaluate_expression",
    "execute_tool",
    "isolated_registry",
    "register_tool",
    "registered_tools",
]
