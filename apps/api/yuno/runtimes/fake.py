"""Deterministic runtime adapter.

Selected with `AGENT_RUNTIME=fake`. Its purpose is twofold:

* CI and unit/integration tests need a runtime whose output is byte-for-byte
  reproducible from the request alone.
* An evaluator without OpenClaw installed must still be able to run the whole
  product end to end.

Behaviour is driven entirely by the request, so the same `TurnRequest` always
produces the same event sequence. Directives can be embedded in the input text
to exercise failure paths:

| Directive             | Effect                                             |
|-----------------------|----------------------------------------------------|
| `[[fail]]`            | terminal `RuntimeRejected`                         |
| `[[unavailable]]`     | retryable `RuntimeUnavailable`                     |
| `[[timeout]]`         | retryable `RuntimeTimeout`                         |
| `[[garbled]]`         | `RuntimeProtocolError`                             |
| `[[slow:N]]`          | sleep N seconds (capped) before completing         |
| `[[notool]]`          | skip the tool call                                 |
| `[[nomessage]]`       | skip the agent-to-agent message                    |
| `[[reject]]`          | complete with `decision: "reject"`                 |
| `[[revise-until:N]]`  | reject while the input's `iteration=k` is below N  |
| `[[leak]]`            | emit a secret-shaped string, to exercise egress    |
| `[[badtool]]`         | request a tool outside the agent's allowlist       |

The value `[[leak]]` produces is fabricated and matches only the *shape* of a
credential. Nothing in this file is or has ever been a real secret; the point is
to prove the egress guardrail fires.

Every completion carries `output_data["decision"]`, which defaults to
`"approve"`. That is what makes a bounded rejection loop demonstrable without a
real model: a workflow can route on `$.output.data.decision` and see a genuine
revise-then-approve cycle driven by the run's own iteration counter.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

from yuno.core.errors import (
    RuntimeProtocolError,
    RuntimeRejected,
    RuntimeTimeout,
    RuntimeUnavailable,
)
from yuno.runtimes.base import (
    RuntimeCompleted,
    RuntimeEvent,
    RuntimeHealth,
    RuntimeMemoryWrite,
    RuntimeMessageRequested,
    RuntimeStarted,
    RuntimeTextDelta,
    RuntimeToolRequested,
    RuntimeToolResult,
    RuntimeUsage,
    ToolCall,
    ToolInvoker,
    TurnRequest,
)

FAKE_RUNTIME_KIND = "fake"
FAKE_RUNTIME_VERSION = "1.0.0"

_MAX_SLEEP_SECONDS = 5.0
_CHUNK_SIZE = 24
_SLOW_PATTERN = re.compile(r"\[\[slow:(\d+(?:\.\d+)?)\]\]")
_REVISE_PATTERN = re.compile(r"\[\[revise-until:(\d+)\]\]")
_ITERATION_PATTERN = re.compile(r"iteration=(\d+)")

APPROVE = "approve"
REJECT = "reject"

# A fabricated AWS-style key: the right shape, no relationship to any account.
FAKE_LEAKED_SECRET = "AKIA" + "EXAMPLEKEY000000"[:16]
DISALLOWED_TOOL = "shell"


class FakeRuntimeAdapter:
    """A runtime that fabricates a plausible, reproducible turn."""

    kind = FAKE_RUNTIME_KIND

    def __init__(
        self,
        *,
        version: str = FAKE_RUNTIME_VERSION,
        tool_invoker_factory: Callable[[TurnRequest], ToolInvoker] | None = None,
    ) -> None:
        self._version = version
        # When the platform provides a bridge, tool calls go through it exactly
        # as they do for a real runtime - so the two are genuinely comparable
        # rather than merely similar. Without one (unit tests constructing this
        # directly) the result is fabricated, which keeps the adapter usable
        # with no database.
        self._tool_invoker_factory = tool_invoker_factory
        self._cancelled: set[str] = set()

    async def health(self) -> RuntimeHealth:
        return RuntimeHealth(
            kind=self.kind,
            healthy=True,
            version=self._version,
            detail="deterministic in-process runtime",
        )

    async def cancel(self, execution_id: str) -> None:
        self._cancelled.add(execution_id)

    async def execute_turn(self, request: TurnRequest) -> AsyncIterator[RuntimeEvent]:
        directives = request.input_text.lower()
        self._raise_for_directives(directives)

        yield RuntimeStarted(execution_id=request.execution_id)

        answer = self.answer_for(request)
        for chunk in _chunks(answer, _CHUNK_SIZE):
            if request.execution_id in self._cancelled:
                return
            yield RuntimeTextDelta(execution_id=request.execution_id, text=chunk)

        if "[[badtool]]" in directives:
            # A runtime asking for a tool it was never offered. The platform has
            # to refuse it rather than trust the filtered list it handed over.
            yield RuntimeToolRequested(
                execution_id=request.execution_id,
                call_id=f"{request.execution_id}:tool:blocked",
                tool_name=DISALLOWED_TOOL,
                arguments={},
            )

        if request.tools and "[[notool]]" not in directives:
            tool = request.tools[0]
            call_id = f"{request.execution_id}:tool:0"
            arguments = _arguments_for(tool.name, request.input_text)
            yield RuntimeToolRequested(
                execution_id=request.execution_id,
                call_id=call_id,
                tool_name=tool.name,
                arguments=arguments,
            )
            yield await self._tool_result(request, call_id, tool.name, arguments)

        recipient = request.input_data.get("replyTo")
        if isinstance(recipient, str) and recipient and "[[nomessage]]" not in directives:
            yield RuntimeMessageRequested(
                execution_id=request.execution_id,
                recipient_slug=recipient,
                subject=f"Result from {request.agent_slug}",
                content={"text": answer},
            )

        await self._apply_delay(directives, request)

        yield RuntimeUsage(
            execution_id=request.execution_id,
            input_tokens=_token_estimate(request.input_text)
            + _token_estimate(request.persona_prompt),
            output_tokens=_token_estimate(answer),
        )

        yield RuntimeCompleted(
            execution_id=request.execution_id,
            output_text=answer,
            output_data={
                "agent": request.agent_slug,
                "digest": _digest(request),
                "decision": decide(request.input_text),
                "iteration": _iteration_of(request.input_text),
            },
            memory_writes=(
                RuntimeMemoryWrite(
                    scope="agent",
                    kind="fact",
                    content=f"Handled a request about: {_summarise(request.input_text)}",
                    importance=1,
                ),
            ),
        )

    # --- helpers ---------------------------------------------------------

    async def _tool_result(
        self,
        request: TurnRequest,
        call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> RuntimeToolResult:
        """Run the tool through the platform, or fabricate one if unwired."""
        if self._tool_invoker_factory is None:
            return RuntimeToolResult(
                execution_id=request.execution_id,
                call_id=call_id,
                tool_name=tool_name,
                ok=True,
                result={"summary": f"{tool_name} returned a deterministic result."},
            )

        invoker = self._tool_invoker_factory(request)
        outcome = await invoker(
            request, ToolCall(call_id=call_id, tool_name=tool_name, arguments=arguments)
        )
        return RuntimeToolResult(
            execution_id=request.execution_id,
            call_id=outcome.call_id,
            tool_name=outcome.tool_name,
            ok=outcome.ok,
            result=outcome.result,
            error=outcome.error,
        )

    @staticmethod
    def answer_for(request: TurnRequest) -> str:
        """The deterministic answer text for a request."""
        memory_note = (
            f" Recalled {len(request.memories)} memory item(s)." if request.memories else ""
        )
        tool_note = (
            f" Tools available: {', '.join(tool.name for tool in request.tools)}."
            if request.tools
            else ""
        )
        leak_note = (
            f" AWS_ACCESS_KEY_ID={FAKE_LEAKED_SECRET}"
            if "[[leak]]" in request.input_text.lower()
            else ""
        )
        return (
            f"[{request.agent_name}] {_summarise(request.input_text)}"
            f"{memory_note}{tool_note}{leak_note}"
            f" (fake-runtime {_digest(request)})"
        )

    @staticmethod
    def _raise_for_directives(directives: str) -> None:
        if "[[fail]]" in directives:
            raise RuntimeRejected("Fake runtime was asked to reject this turn.")
        if "[[unavailable]]" in directives:
            raise RuntimeUnavailable("Fake runtime is unavailable.")
        if "[[timeout]]" in directives:
            raise RuntimeTimeout("Fake runtime exceeded its deadline.")
        if "[[garbled]]" in directives:
            raise RuntimeProtocolError("Fake runtime emitted unparseable output.")

    @staticmethod
    async def _apply_delay(directives: str, request: TurnRequest) -> None:
        match = _SLOW_PATTERN.search(directives)
        if not match:
            return
        requested = min(float(match.group(1)), _MAX_SLEEP_SECONDS)
        remaining = (request.deadline_at - datetime.now(UTC)).total_seconds()
        if requested >= remaining:
            raise RuntimeTimeout("Fake runtime would exceed the turn deadline.")
        await asyncio.sleep(requested)


def decide(input_text: str) -> str:
    """The deterministic review verdict carried on every completion.

    `[[revise-until:N]]` rejects while the input's `iteration=k` is below N,
    which is what lets a workflow demonstrate a real revise-then-approve cycle:
    the iteration comes from the run's own loop counter, not from the clock.
    """
    lowered = input_text.lower()
    if "[[reject]]" in lowered:
        return REJECT

    match = _REVISE_PATTERN.search(lowered)
    if match is None:
        return APPROVE
    return REJECT if _iteration_of(lowered) < int(match.group(1)) else APPROVE


def _iteration_of(input_text: str) -> int:
    match = _ITERATION_PATTERN.search(input_text)
    return int(match.group(1)) if match else 0


def _arguments_for(tool_name: str, input_text: str) -> dict[str, Any]:
    """Plausible arguments for a known tool, so a real one can actually run."""
    if tool_name == "calculator":
        return {"expression": "6*7"}
    if tool_name == "current_time":
        return {}
    return {"query": _summarise(input_text)}


def _chunks(text: str, size: int) -> list[str]:
    return [text[index : index + size] for index in range(0, len(text), size)] or [""]


def _summarise(text: str) -> str:
    cleaned = re.sub(r"\[\[[^\]]*\]\]", "", text).strip()
    if not cleaned:
        return "an empty request"
    return cleaned if len(cleaned) <= 160 else cleaned[:157] + "..."


def _digest(request: TurnRequest) -> str:
    """Stable short hash over the semantic parts of the request."""
    material = "|".join(
        [
            request.agent_slug,
            request.persona_prompt,
            request.input_text,
            request.model.model,
            f"{request.model.temperature:.3f}",
            ",".join(tool.name for tool in request.tools),
            ",".join(memory.id for memory in request.memories),
        ]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]


def _token_estimate(text: str) -> int:
    """Rough, deterministic stand-in for a tokenizer."""
    return max(1, len(text) // 4)


__all__ = ["FAKE_RUNTIME_KIND", "FAKE_RUNTIME_VERSION", "FakeRuntimeAdapter"]
