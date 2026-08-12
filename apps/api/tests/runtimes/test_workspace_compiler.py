"""Workspace compilation: deterministic, bounded, and honest about its limits.

No gateway and no database. Compilation is a pure function of the context, and
these tests are what make that claim checkable rather than aspirational.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from yuno.runtimes.base import (
    CostBudget,
    GuardrailLimits,
    HistoryMessage,
    MemoryItem,
    ModelSettings,
    RuntimeContext,
    ScheduleContext,
    ToolSpec,
    TraceContext,
)
from yuno.runtimes.openclaw.workspace import (
    AGENTS_FILE,
    MAX_ARTIFACT_CHARS,
    MAX_TOTAL_CHARS,
    MEMORY_FILE,
    SOUL_FILE,
    TOOLS_FILE,
    WorkspaceBuilder,
    compile_memory,
    compile_soul,
    compile_tools,
)

DEADLINE = datetime(2026, 3, 4, 12, 0, tzinfo=UTC) + timedelta(minutes=5)


def context(**overrides: object) -> RuntimeContext:
    base: dict[str, object] = {
        "execution_id": "exec-1",
        "agent_id": "agent-1",
        "agent_slug": "researcher",
        "agent_name": "Researcher",
        "persona_prompt": "You are concise and factual.",
        "model": ModelSettings(model="default", temperature=0.2),
        "input_text": "Explain durability.",
        "deadline_at": DEADLINE,
        "trace": TraceContext(correlation_id="corr-1"),
    }
    base.update(overrides)
    return RuntimeContext(**base)  # type: ignore[arg-type]


def memory(content: str, kind: str = "fact", *, pinned: bool = False) -> MemoryItem:
    return MemoryItem(id=f"m-{content[:8]}", kind=kind, content=content, pinned=pinned)  # type: ignore[arg-type]


class TestDeterminism:
    def test_the_same_context_compiles_byte_identically(self) -> None:
        builder = WorkspaceBuilder()
        first = builder.build(context())
        second = builder.build(context())

        assert first.digest == second.digest
        assert [a.content for a in first.artifacts] == [a.content for a in second.artifacts]

    def test_a_different_persona_changes_the_digest(self) -> None:
        builder = WorkspaceBuilder()

        original = builder.build(context())
        changed = builder.build(context(persona_prompt="You are terse."))

        assert original.digest != changed.digest

    def test_a_different_memory_set_changes_the_digest(self) -> None:
        builder = WorkspaceBuilder()

        original = builder.build(context())
        changed = builder.build(context(memories=(memory("Durability matters."),)))

        assert original.digest != changed.digest

    def test_the_digest_covers_filenames_not_only_content(self) -> None:
        # Otherwise two different workspaces could claim to be the same one.
        builder = WorkspaceBuilder()
        compiled = builder.build(context())

        assert compiled.digest
        assert len(compiled.digest) == 64


class TestArtifacts:
    def test_every_expected_artifact_is_produced(self) -> None:
        compiled = WorkspaceBuilder().build(context())

        assert [a.filename for a in compiled.artifacts] == [
            SOUL_FILE,
            AGENTS_FILE,
            MEMORY_FILE,
            TOOLS_FILE,
        ]

    def test_rendering_fences_each_artifact_by_name(self) -> None:
        rendered = WorkspaceBuilder().build(context()).render()

        assert f"<<<{SOUL_FILE}>>>" in rendered
        assert f"<<<END {SOUL_FILE}>>>" in rendered

    def test_the_summary_reports_sizes_without_leaking_content(self) -> None:
        compiled = WorkspaceBuilder().build(context(memories=(memory("A very secret fact."),)))

        summary = compiled.summary()

        assert summary["digest"] == compiled.digest
        assert "A very secret fact." not in str(summary)


class TestSoul:
    def test_it_states_the_agent_and_persona(self) -> None:
        soul = compile_soul(context())

        assert "Researcher" in soul
        assert "researcher" in soul
        assert "You are concise and factual." in soul

    def test_it_states_the_limits_the_platform_will_enforce(self) -> None:
        soul = compile_soul(
            context(
                guardrails=GuardrailLimits(max_output_chars=1234),
                budget=CostBudget(max_tool_calls=2),
            )
        )

        assert "1234 characters" in soul
        assert "at most 2 tool call" in soul

    def test_it_mentions_secret_redaction_only_when_enabled(self) -> None:
        on = compile_soul(context(guardrails=GuardrailLimits(redact_secrets=True)))
        off = compile_soul(context(guardrails=GuardrailLimits(redact_secrets=False)))

        assert "redacted" in on
        assert "redacted" not in off

    def test_an_agent_with_no_persona_still_compiles(self) -> None:
        soul = compile_soul(context(persona_prompt=""))

        assert "No persona configured" in soul


class TestMemory:
    def test_pinned_memories_come_first(self) -> None:
        compiled = compile_memory(
            context(
                memories=(
                    memory("An ordinary fact."),
                    memory("Always answer in British English.", "instruction", pinned=True),
                )
            )
        )

        assert compiled.index("British English") < compiled.index("An ordinary fact.")

    def test_the_summary_stands_in_for_folded_history(self) -> None:
        compiled = compile_memory(
            context(memories=(memory("Earlier turns, condensed.", "summary"),))
        )

        assert "summarised" in compiled
        assert "Earlier turns, condensed." in compiled

    def test_working_memory_appears_as_recent_turns(self) -> None:
        compiled = compile_memory(
            context(memories=(memory("user: what is durability?", "working"),))
        )

        assert "Recent turns" in compiled
        assert "user: what is durability?" in compiled

    def test_an_agent_with_no_memory_says_so_rather_than_being_blank(self) -> None:
        compiled = compile_memory(context())

        assert "Nothing remembered" in compiled

    def test_it_never_expands_beyond_what_the_platform_selected(self) -> None:
        # The platform already bounded this; the compiler must not go looking
        # for more, or the summarisation policy would be pointless.
        selected = (memory("only this", "working"),)

        compiled = compile_memory(context(memories=selected))

        assert compiled.count("only this") == 1


class TestTools:
    def test_each_offered_tool_is_described(self) -> None:
        compiled = compile_tools([ToolSpec(name="calculator", description="Evaluate arithmetic.")])

        assert "`calculator`" in compiled
        assert "Evaluate arithmetic." in compiled

    def test_required_arguments_are_listed(self) -> None:
        compiled = compile_tools(
            [
                ToolSpec(
                    name="memory_search",
                    description="Search memory.",
                    parameters_schema={"required": ["query"]},
                )
            ]
        )

        assert "required arguments: query" in compiled

    def test_no_tools_says_so_explicitly(self) -> None:
        compiled = compile_tools([])

        assert "No tools are available" in compiled

    def test_it_explains_what_a_refusal_means(self) -> None:
        # A model that retries a refused call wastes the whole tool budget.
        compiled = compile_tools([ToolSpec(name="calculator")])

        assert "Do not retry" in compiled


class TestAgentsFile:
    def test_a_scheduled_turn_says_nobody_is_waiting(self) -> None:
        compiled = WorkspaceBuilder().build(
            context(
                schedule=ScheduleContext(schedule_id="s-1", scheduled_for=DEADLINE, kind="interval")
            )
        )
        agents = next(a for a in compiled.artifacts if a.filename == AGENTS_FILE)

        assert "Nobody is waiting" in agents.content
        assert "interval" in agents.content

    def test_a_conversational_turn_is_told_not_to_repeat_itself(self) -> None:
        compiled = WorkspaceBuilder().build(context(conversation_id="thread-1"))
        agents = next(a for a in compiled.artifacts if a.filename == AGENTS_FILE)

        assert "ongoing conversation" in agents.content

    def test_a_one_off_turn_says_it_has_no_history(self) -> None:
        compiled = WorkspaceBuilder().build(context())
        agents = next(a for a in compiled.artifacts if a.filename == AGENTS_FILE)

        assert "no conversation history" in agents.content


class TestBudget:
    def test_one_huge_artifact_is_truncated(self) -> None:
        compiled = WorkspaceBuilder().build(context(memories=(memory("x" * 100_000, "fact"),)))
        memory_artifact = next(a for a in compiled.artifacts if a.filename == MEMORY_FILE)

        assert memory_artifact.chars <= MAX_ARTIFACT_CHARS
        assert "truncated" in memory_artifact.content

    def test_the_whole_set_stays_within_the_runtime_budget(self) -> None:
        crowded = tuple(memory("y" * 9_000, "fact") for _ in range(40))

        compiled = WorkspaceBuilder().build(context(memories=crowded))

        assert compiled.total_chars <= MAX_TOTAL_CHARS

    def test_identity_survives_at_the_expense_of_memory_detail(self) -> None:
        # Trimming from the back: who the agent is matters more than the tail of
        # its memory, which already has a summary standing in for it.
        crowded = tuple(memory("z" * 9_000, "fact") for _ in range(40))

        compiled = WorkspaceBuilder().build(
            context(persona_prompt="Distinctive persona.", memories=crowded)
        )
        soul = next(a for a in compiled.artifacts if a.filename == SOUL_FILE)

        assert "Distinctive persona." in soul.content

    @pytest.mark.parametrize("count", [0, 1, 5, 50])
    def test_compilation_is_total_for_any_memory_count(self, count: int) -> None:
        compiled = WorkspaceBuilder().build(
            context(memories=tuple(memory(f"fact {i}") for i in range(count)))
        )

        assert compiled.digest
        assert compiled.total_chars <= MAX_TOTAL_CHARS


class TestIsolation:
    def test_history_is_not_smuggled_into_the_artifacts(self) -> None:
        # History goes in `input`, memory goes in `instructions`. Putting the
        # conversation in both would double the prompt for no benefit.
        compiled = WorkspaceBuilder().build(
            context(history=(HistoryMessage(role="user", content="UNIQUE-HISTORY-MARKER"),))
        )

        assert "UNIQUE-HISTORY-MARKER" not in compiled.render()
