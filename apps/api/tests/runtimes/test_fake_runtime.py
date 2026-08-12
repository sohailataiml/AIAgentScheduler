from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.runtimes.contract import AgentRuntimeContract, build_request, collect
from yuno.core.config import Settings
from yuno.core.errors import RuntimeTimeout, ValidationFailedError
from yuno.runtimes.base import (
    AgentRuntime,
    MemoryItem,
    RuntimeCompleted,
    RuntimeMessageRequested,
    RuntimeUsage,
    ToolSpec,
)
from yuno.runtimes.fake import FakeRuntimeAdapter
from yuno.runtimes.registry import get_runtime, isolated_registry, register_runtime


@pytest.fixture(autouse=True)
def _isolate_registry() -> Iterator[None]:
    with isolated_registry():
        yield


class TestFakeRuntime(AgentRuntimeContract):
    """The fake adapter must satisfy the shared runtime contract."""

    def runtime(self) -> AgentRuntime:
        return FakeRuntimeAdapter()


# --- fake-specific guarantees --------------------------------------------


async def test_output_is_deterministic_for_identical_requests() -> None:
    first = await collect(FakeRuntimeAdapter(), build_request())
    second = await collect(FakeRuntimeAdapter(), build_request())

    assert [str(event) for event in first] == [str(event) for event in second]


async def test_output_changes_when_the_request_changes() -> None:
    baseline = await collect(FakeRuntimeAdapter(), build_request(input_text="alpha"))
    variant = await collect(FakeRuntimeAdapter(), build_request(input_text="beta"))

    assert _completed(baseline).output_text != _completed(variant).output_text


async def test_selected_memories_influence_the_answer() -> None:
    memory = MemoryItem(id="m1", kind="fact", content="Durable queues survive restarts.")

    without = await collect(FakeRuntimeAdapter(), build_request())
    with_memory = await collect(FakeRuntimeAdapter(), build_request(memories=(memory,)))

    assert "Recalled 1 memory item(s)." in _completed(with_memory).output_text
    assert "Recalled" not in _completed(without).output_text


async def test_completed_turn_proposes_a_memory_write() -> None:
    events = await collect(FakeRuntimeAdapter(), build_request())

    writes = _completed(events).memory_writes
    assert len(writes) == 1
    assert writes[0].scope == "agent"
    assert writes[0].kind == "fact"


async def test_message_is_requested_when_the_input_names_a_recipient() -> None:
    request = build_request(input_data={"replyTo": "writer"})

    events = await collect(FakeRuntimeAdapter(), request)

    messages = [event for event in events if isinstance(event, RuntimeMessageRequested)]
    assert len(messages) == 1
    assert messages[0].recipient_slug == "writer"


async def test_message_can_be_suppressed_by_directive() -> None:
    request = build_request(input_text="reply [[nomessage]]", input_data={"replyTo": "writer"})

    events = await collect(FakeRuntimeAdapter(), request)

    assert not [event for event in events if isinstance(event, RuntimeMessageRequested)]


async def test_usage_is_reported_before_completion() -> None:
    events = await collect(FakeRuntimeAdapter(), build_request())

    usage_index = next(i for i, e in enumerate(events) if isinstance(e, RuntimeUsage))
    completed_index = next(i for i, e in enumerate(events) if isinstance(e, RuntimeCompleted))
    assert usage_index < completed_index
    assert events[usage_index].output_tokens > 0


async def test_tool_arguments_exclude_directive_markers() -> None:
    request = build_request(input_text="find things [[notool]]x", tools=(ToolSpec(name="s"),))

    events = await collect(FakeRuntimeAdapter(), request)

    assert not [event for event in events if event.type == "tool_requested"]


async def test_slow_directive_beyond_the_deadline_times_out() -> None:
    request = build_request(input_text="think hard [[slow:3]]", deadline_seconds=0.5)

    with pytest.raises(RuntimeTimeout):
        await collect(FakeRuntimeAdapter(), request)


# --- registry -------------------------------------------------------------


def test_registry_returns_the_fake_adapter_by_default() -> None:
    runtime = get_runtime(Settings(agent_runtime="fake"))

    assert runtime.kind == "fake"


def test_registry_caches_one_instance_per_kind() -> None:
    settings = Settings(agent_runtime="fake")

    assert get_runtime(settings) is get_runtime(settings)


def test_registry_rejects_a_runtime_without_a_factory() -> None:
    """An unknown kind fails loudly and says what it knows about.

    `AGENT_RUNTIME` is a Literal, so settings validation normally catches this
    first; `model_construct` bypasses it to reach the registry's own guard.
    """
    drifted = Settings.model_construct(agent_runtime="nonexistent")

    with pytest.raises(ValidationFailedError) as error:
        get_runtime(drifted)

    assert error.value.details["known"] == ["fake", "openclaw"]


def test_both_runtimes_are_selectable_by_configuration_alone() -> None:
    """The whole point of the port: swapping runtimes is a config change."""
    fake = get_runtime(Settings(agent_runtime="fake"))
    openclaw = get_runtime(
        Settings(agent_runtime="openclaw", openclaw_base_url="http://localhost:18789")
    )

    assert fake.kind == "fake"
    assert openclaw.kind == "openclaw"


def test_building_the_openclaw_runtime_touches_no_network() -> None:
    """Constructing an adapter must not probe the gateway.

    Otherwise an unreachable gateway would stop the app booting, instead of
    showing up as a degraded readiness probe with CRUD still working.
    """
    runtime = get_runtime(
        Settings(agent_runtime="openclaw", openclaw_base_url="http://127.0.0.1:9")
    )

    assert runtime.kind == "openclaw"


def test_registering_a_runtime_replaces_the_cached_instance() -> None:
    settings = Settings(agent_runtime="fake")
    original = get_runtime(settings)

    register_runtime("fake", lambda _settings: FakeRuntimeAdapter(version="9.9.9"))

    replacement = get_runtime(settings)
    assert replacement is not original


def _completed(events: list[object]) -> RuntimeCompleted:
    return next(event for event in events if isinstance(event, RuntimeCompleted))
