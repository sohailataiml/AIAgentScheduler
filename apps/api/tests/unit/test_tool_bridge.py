"""The tool bridge and the registry behind it.

The bridge is the only thing standing between a runtime asking for a tool and
the platform running one, so what it refuses matters more than what it allows.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from yuno.domain.policies import ToolPolicy
from yuno.runtimes.base import ModelSettings, RuntimeContext, ToolCall, TraceContext
from yuno.services.tool_bridge import ToolBridge
from yuno.services.tools import (
    MAX_EXPRESSION_CHARS,
    ToolInvocation,
    describe_tool,
    describe_tools,
    evaluate_expression,
    isolated_registry,
    registered_tools,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _restore_registry() -> object:
    """Keep a test that registers a tool from changing what the next one sees."""
    with isolated_registry():
        yield


def context() -> RuntimeContext:
    return RuntimeContext(
        execution_id="exec-1",
        agent_id="",
        agent_slug="researcher",
        agent_name="Researcher",
        persona_prompt="Be concise.",
        model=ModelSettings(model="default"),
        input_text="hello",
        deadline_at=datetime.now(UTC) + timedelta(minutes=1),
        trace=TraceContext(correlation_id="c1"),
    )


def call(name: str = "calculator", **arguments: object) -> ToolCall:
    return ToolCall(call_id="call_1", tool_name=name, arguments=dict(arguments))


class TestRegistry:
    def test_the_registry_offers_only_real_tools(self) -> None:
        assert registered_tools() == ["calculator", "current_time", "memory_search"]

    def test_an_unimplemented_name_is_not_offered_at_all(self) -> None:
        # Offering a capability the platform lacks teaches the model to ask for
        # things that can never work.
        assert describe_tool("teleport") is None

    def test_describing_a_mixed_allowlist_silently_drops_the_unknown(self) -> None:
        specs = describe_tools(["calculator", "teleport", "current_time"])

        assert [spec.name for spec in specs] == ["calculator", "current_time"]

    def test_every_tool_publishes_a_schema(self) -> None:
        for name in registered_tools():
            spec = describe_tool(name)
            assert spec is not None
            assert spec.description
            assert spec.parameters_schema.get("type") == "object"


class TestGuardrails:
    async def test_an_allowed_tool_runs(self) -> None:
        bridge = ToolBridge(policy=ToolPolicy(allowed=["calculator"]))

        outcome = await bridge(context(), call(expression="2+2"))

        assert outcome.ok is True
        assert outcome.result["result"] == 4

    async def test_a_tool_outside_the_allowlist_is_refused(self) -> None:
        bridge = ToolBridge(policy=ToolPolicy(allowed=["current_time"]))

        outcome = await bridge(context(), call("calculator", expression="2+2"))

        assert outcome.ok is False
        assert outcome.refused is True
        assert bridge.calls_made == 0

    async def test_a_platform_blocked_tool_is_refused_even_if_configured(self) -> None:
        drifted = ToolPolicy.model_construct(allowed=["shell"], max_calls_per_turn=4)
        bridge = ToolBridge(policy=drifted)

        outcome = await bridge(context(), call("shell"))

        assert outcome.refused is True

    async def test_the_per_turn_budget_is_enforced(self) -> None:
        bridge = ToolBridge(policy=ToolPolicy(allowed=["calculator"], max_calls_per_turn=2))

        first = await bridge(context(), call(expression="1+1"))
        second = await bridge(context(), call(expression="2+2"))
        third = await bridge(context(), call(expression="3+3"))

        assert first.ok and second.ok
        assert third.refused is True

    async def test_a_failing_tool_still_spends_its_budget(self) -> None:
        # Otherwise a tool that always fails is a free infinite retry loop.
        bridge = ToolBridge(policy=ToolPolicy(allowed=["calculator"], max_calls_per_turn=1))

        await bridge(context(), call(expression="1/0"))
        second = await bridge(context(), call(expression="1+1"))

        assert second.refused is True

    async def test_a_refusal_is_recorded_for_the_audit_trail(self) -> None:
        bridge = ToolBridge(policy=ToolPolicy(allowed=[]))

        await bridge(context(), call("calculator"))

        assert len(bridge.verdicts) == 1
        assert bridge.verdicts[0].rule == "tool_not_allowed"

    async def test_a_refusal_is_distinguishable_from_a_failure(self) -> None:
        # The model should retry a failure and never retry a refusal.
        allowed = ToolBridge(policy=ToolPolicy(allowed=["calculator"]))
        refused = ToolBridge(policy=ToolPolicy(allowed=[]))

        failure = await allowed(context(), call(expression="1/0"))
        refusal = await refused(context(), call("calculator"))

        assert failure.refused is False
        assert refusal.refused is True


class TestExecution:
    async def test_an_unimplemented_tool_fails_without_being_a_refusal(self) -> None:
        policy = ToolPolicy.model_construct(allowed=["teleport"], max_calls_per_turn=4)
        bridge = ToolBridge(policy=policy)

        outcome = await bridge(context(), call("teleport"))

        assert outcome.ok is False
        assert outcome.refused is False
        assert "No implementation" in (outcome.error or "")

    async def test_a_tool_that_raises_does_not_kill_the_turn(self) -> None:
        from yuno.services.tools import ToolDefinition, register_tool

        async def explode(_invocation: ToolInvocation) -> dict[str, object]:
            raise RuntimeError("boom")

        register_tool(ToolDefinition(name="explodes", description="Always fails.", handler=explode))
        policy = ToolPolicy.model_construct(allowed=["explodes"], max_calls_per_turn=4)

        outcome = await ToolBridge(policy=policy)(context(), call("explodes"))

        assert outcome.ok is False
        assert "RuntimeError" in (outcome.error or "")

    async def test_a_huge_result_is_bounded(self) -> None:
        from yuno.services.tools import ToolDefinition, register_tool

        async def chatty(_invocation: ToolInvocation) -> dict[str, object]:
            return {"data": "x" * 50_000}

        register_tool(ToolDefinition(name="chatty", description="Says too much.", handler=chatty))
        policy = ToolPolicy.model_construct(allowed=["chatty"], max_calls_per_turn=4)

        outcome = await ToolBridge(policy=policy)(context(), call("chatty"))

        assert outcome.result.get("truncated") is True

    async def test_timing_is_recorded(self) -> None:
        bridge = ToolBridge(policy=ToolPolicy(allowed=["current_time"]))

        outcome = await bridge(context(), call("current_time"))

        assert outcome.duration_ms >= 0


class TestCalculator:
    @pytest.mark.parametrize(
        ("expression", "expected"),
        [("2+2", 4), ("(17 * 23) / 4", 97.75), ("-5 + 3", -2), ("2 ** 8", 256)],
    )
    def test_it_evaluates_arithmetic(self, expression: str, expected: float) -> None:
        assert evaluate_expression(expression) == expected

    @pytest.mark.parametrize(
        "expression",
        [
            "__import__('os').system('rm -rf /')",
            "open('/etc/passwd').read()",
            "[x for x in range(10)]",
            "lambda: 1",
            "1 if True else 2",
            "'a' * 5",
        ],
    )
    def test_it_refuses_anything_that_is_not_arithmetic(self, expression: str) -> None:
        # No name, call, attribute, or comprehension survives the AST walk, so
        # there is nowhere for an injection to hide.
        with pytest.raises(ValueError):
            evaluate_expression(expression)

    def test_division_by_zero_is_a_clear_error_not_a_crash(self) -> None:
        with pytest.raises(ValueError, match="division by zero"):
            evaluate_expression("1/0")

    def test_an_enormous_exponent_cannot_wedge_the_worker(self) -> None:
        with pytest.raises(ValueError, match="exponent"):
            evaluate_expression("9 ** 9999")

    def test_an_over_long_expression_is_refused(self) -> None:
        with pytest.raises(ValueError, match="exceeds"):
            evaluate_expression("1+" * MAX_EXPRESSION_CHARS + "1")


class TestCurrentTime:
    async def test_it_answers_in_utc(self) -> None:
        bridge = ToolBridge(policy=ToolPolicy(allowed=["current_time"]))

        outcome = await bridge(context(), call("current_time"))

        assert outcome.ok is True
        assert "utc" in outcome.result

    async def test_it_converts_to_a_named_timezone(self) -> None:
        bridge = ToolBridge(policy=ToolPolicy(allowed=["current_time"]))

        outcome = await bridge(context(), call("current_time", timezone="Asia/Tokyo"))

        assert outcome.result["timezone"] == "Asia/Tokyo"
        assert "local" in outcome.result

    async def test_an_unknown_timezone_is_reported_not_raised(self) -> None:
        bridge = ToolBridge(policy=ToolPolicy(allowed=["current_time"]))

        outcome = await bridge(context(), call("current_time", timezone="Mars/Olympus"))

        assert outcome.ok is True
        assert "not a known IANA timezone" in str(outcome.result["error"])
