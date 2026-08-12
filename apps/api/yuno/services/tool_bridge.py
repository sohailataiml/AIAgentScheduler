"""The bridge between a runtime asking for a tool and the platform running one.

    runtime -> ToolBridge -> tool registry -> tool

Nothing about this is a pass-through. Every call is re-checked against the
agent's allowlist and per-turn budget *before* the registry is reached, because
the list handed to the runtime is an offer, not a permission - and a runtime
that asks for something outside it is precisely the case guardrails exist for.

The bridge satisfies the `ToolInvoker` protocol, so an adapter depends on a
single callable and never imports the guardrail pipeline, the registry, or a
database session.
"""

from __future__ import annotations

import time
import uuid

from yuno.core.logging import get_logger
from yuno.domain.guardrails import GuardrailVerdict, check_tool_budget, check_tool_request
from yuno.domain.policies import ToolPolicy
from yuno.runtimes.base import ToolCall, ToolOutcome, TurnRequest
from yuno.services.tools import MAX_RESULT_CHARS, ToolInvocation, execute_tool

logger = get_logger("yuno.tool_bridge")


class ToolBridge:
    """Executes tool calls on behalf of a runtime, subject to guardrails.

    One bridge per turn: it counts the calls it has allowed, which is what makes
    the per-turn budget enforceable at all. A runtime that loops on tool calls
    runs out of budget rather than running forever.
    """

    def __init__(
        self,
        *,
        policy: ToolPolicy,
        agent_id: uuid.UUID | None = None,
        workspace_id: uuid.UUID | None = None,
    ) -> None:
        self._policy = policy
        self._agent_id = agent_id
        self._workspace_id = workspace_id
        self._calls_made = 0
        self.verdicts: list[GuardrailVerdict] = []
        """Refusals collected for the settle transaction to record."""

    @property
    def calls_made(self) -> int:
        return self._calls_made

    async def __call__(self, context: TurnRequest, call: ToolCall) -> ToolOutcome:
        started = time.monotonic()

        refusal = self._screen(call)
        if refusal is not None:
            self.verdicts.append(refusal)
            logger.info(
                "tool.refused",
                tool=call.tool_name,
                rule=refusal.rule,
                execution_id=context.execution_id,
            )
            return ToolOutcome(
                call_id=call.call_id,
                tool_name=call.tool_name,
                ok=False,
                error=refusal.reason,
                refused=True,
                duration_ms=_elapsed_ms(started),
            )

        # Counted before running: a tool that fails still consumed its budget,
        # or a failing tool would be a free retry loop.
        self._calls_made += 1

        try:
            result = await execute_tool(
                call.tool_name,
                ToolInvocation(
                    arguments=dict(call.arguments),
                    agent_id=self._agent_id,
                    workspace_id=self._workspace_id,
                    conversation_id=context.conversation_id,
                ),
            )
        except KeyError:
            # Configured but not implemented. Reported as a plain failure rather
            # than a refusal: the agent did nothing wrong, the platform simply
            # has no such tool.
            return ToolOutcome(
                call_id=call.call_id,
                tool_name=call.tool_name,
                ok=False,
                error=f"No implementation is registered for tool '{call.tool_name}'.",
                duration_ms=_elapsed_ms(started),
            )
        except Exception as failure:  # noqa: BLE001 - a tool must not kill a turn
            logger.warning(
                "tool.failed",
                tool=call.tool_name,
                error=type(failure).__name__,
                execution_id=context.execution_id,
            )
            return ToolOutcome(
                call_id=call.call_id,
                tool_name=call.tool_name,
                ok=False,
                error=f"{type(failure).__name__}: {failure}",
                duration_ms=_elapsed_ms(started),
            )

        return ToolOutcome(
            call_id=call.call_id,
            tool_name=call.tool_name,
            ok=True,
            result=_bounded(result),
            duration_ms=_elapsed_ms(started),
        )

    def _screen(self, call: ToolCall) -> GuardrailVerdict | None:
        """The guardrail pass. Returns the verdict that refused, or None."""
        budget = check_tool_budget(self._calls_made, self._policy)
        if not budget.allowed:
            return budget
        allowed = check_tool_request(call.tool_name, self._policy)
        if not allowed.allowed:
            return allowed
        return None


def _bounded(result: dict[str, object]) -> dict[str, object]:
    """Keep a chatty tool from blowing the next request's prompt budget."""
    import json

    encoded = json.dumps(result, default=str)
    if len(encoded) <= MAX_RESULT_CHARS:
        return result
    return {
        "truncated": True,
        "originalChars": len(encoded),
        "preview": encoded[:MAX_RESULT_CHARS],
    }


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


__all__ = ["ToolBridge"]
