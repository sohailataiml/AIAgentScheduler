from __future__ import annotations

import pytest
from pydantic import ValidationError

from yuno.domain.policies import (
    GuardrailPolicy,
    MemoryPolicy,
    PersonaConfig,
    RuntimeConfig,
    ScheduleConfig,
    ToolPolicy,
)


class TestPersonaConfig:
    def test_requires_a_prompt(self) -> None:
        with pytest.raises(ValidationError):
            PersonaConfig(persona_prompt="")

    @pytest.mark.parametrize("temperature", [-0.1, 2.1])
    def test_rejects_out_of_range_temperature(self, temperature: float) -> None:
        with pytest.raises(ValidationError):
            PersonaConfig(persona_prompt="be helpful", temperature=temperature)

    def test_rejects_unknown_fields(self) -> None:
        """A typo in a policy must fail loudly, not be silently ignored."""
        with pytest.raises(ValidationError):
            PersonaConfig.model_validate({"persona_prompt": "hi", "temprature": 0.5})


class TestRuntimeConfig:
    def test_secret_refs_must_be_names_not_values(self) -> None:
        with pytest.raises(ValidationError, match="secret reference"):
            RuntimeConfig(secret_refs=["sk-live-abc123"])

    def test_accepts_upper_snake_case_references(self) -> None:
        config = RuntimeConfig(secret_refs=["SEARCH_API_KEY"])

        assert config.secret_refs == ["SEARCH_API_KEY"]

    @pytest.mark.parametrize("timeout", [1, 5_000])
    def test_rejects_timeouts_outside_bounds(self, timeout: int) -> None:
        with pytest.raises(ValidationError):
            RuntimeConfig(timeout_seconds=timeout)


class TestToolPolicy:
    def test_empty_allowlist_means_no_tools(self) -> None:
        assert ToolPolicy().allowed == []

    @pytest.mark.parametrize("tool", ["shell", "bash", "exec", "python", "file_write"])
    def test_rejects_high_risk_tools(self, tool: str) -> None:
        with pytest.raises(ValidationError, match="not permitted"):
            ToolPolicy(allowed=[tool])

    def test_rejects_duplicates(self) -> None:
        with pytest.raises(ValidationError, match="twice"):
            ToolPolicy(allowed=["safe_search", "safe_search"])

    def test_rejects_malformed_names(self) -> None:
        with pytest.raises(ValidationError, match="valid tool name"):
            ToolPolicy(allowed=["Safe Search!"])


class TestMemoryPolicy:
    def test_defaults_to_agent_scope(self) -> None:
        assert MemoryPolicy().scopes == ["agent"]

    def test_rejects_duplicate_scopes(self) -> None:
        with pytest.raises(ValidationError, match="unique"):
            MemoryPolicy(scopes=["agent", "agent"])

    def test_rejects_enabled_memory_with_a_zero_budget(self) -> None:
        with pytest.raises(ValidationError, match="budget is zero"):
            MemoryPolicy(enabled=True, max_items=0, max_chars=0)

    def test_rejects_runtime_writes_with_no_writable_kinds(self) -> None:
        with pytest.raises(ValidationError, match="writable kinds"):
            MemoryPolicy(allow_runtime_writes=True, writable_kinds=[])

    def test_disabled_memory_may_have_a_zero_budget(self) -> None:
        policy = MemoryPolicy(enabled=False, max_items=0, max_chars=0)

        assert policy.enabled is False


class TestGuardrailPolicy:
    def test_rejects_an_invalid_regular_expression(self) -> None:
        with pytest.raises(ValidationError, match="valid regular expression"):
            GuardrailPolicy(prohibited_output_patterns=["(unclosed"])

    def test_accepts_a_valid_pattern(self) -> None:
        policy = GuardrailPolicy(prohibited_output_patterns=[r"YUNO-SECRET-\d+"])

        assert policy.prohibited_output_patterns == [r"YUNO-SECRET-\d+"]

    def test_rejects_a_blank_pattern(self) -> None:
        with pytest.raises(ValidationError, match="not be blank"):
            GuardrailPolicy(prohibited_output_patterns=["   "])

    def test_rejects_a_malformed_recipient_slug(self) -> None:
        with pytest.raises(ValidationError, match="valid agent slug"):
            GuardrailPolicy(allowed_message_recipients=["Not A Slug"])


class TestScheduleConfig:
    def test_accepts_a_five_field_cron(self) -> None:
        config = ScheduleConfig(cron="0 9 * * 1-5", timezone="Europe/Berlin")

        assert config.cron == "0 9 * * 1-5"

    def test_rejects_a_six_field_cron(self) -> None:
        with pytest.raises(ValidationError, match="exactly five fields"):
            ScheduleConfig(cron="0 0 9 * * 1-5")

    def test_rejects_an_invalid_expression(self) -> None:
        with pytest.raises(ValidationError, match="not a valid cron"):
            ScheduleConfig(cron="99 99 * * *")

    def test_rejects_an_unknown_timezone(self) -> None:
        with pytest.raises(ValidationError, match="IANA timezone"):
            ScheduleConfig(cron="0 9 * * *", timezone="Mars/Olympus")
