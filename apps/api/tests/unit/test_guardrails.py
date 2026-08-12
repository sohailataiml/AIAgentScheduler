from __future__ import annotations

import pytest

from yuno.domain.enums import GuardrailDecision, GuardrailStage
from yuno.domain.guardrails import (
    REDACTION_PLACEHOLDER,
    check_egress,
    check_ingress,
    check_message_request,
    check_pre_runtime,
    check_tool_budget,
    check_tool_request,
    content_hash,
    filter_tools,
    redact_secrets,
)
from yuno.domain.policies import GuardrailPolicy, ToolPolicy

# Fabricated values with the right *shape* and no relationship to any real
# credential. The point of the fixture is the pattern, never a usable secret.
FAKE_AWS_KEY = "AKIA" + "Q" * 16
FAKE_GITHUB_TOKEN = "ghp_" + "0" * 36
FAKE_OPENAI_KEY = "sk-" + "a" * 32
FAKE_SLACK_TOKEN = "xoxb-" + "1" * 12 + "-abcdefghij"


class TestIngress:
    def test_allows_input_within_the_limit(self) -> None:
        policy = GuardrailPolicy(max_input_chars=100)

        verdict = check_ingress("x" * 100, policy)

        assert verdict.decision is GuardrailDecision.ALLOW
        assert verdict.stage is GuardrailStage.INGRESS
        assert verdict.content == "x" * 100
        assert verdict.allowed

    def test_blocks_oversized_input(self) -> None:
        policy = GuardrailPolicy(max_input_chars=10)

        verdict = check_ingress("x" * 11, policy)

        assert verdict.decision is GuardrailDecision.BLOCK
        assert verdict.rule == "max_input_chars"
        assert verdict.details == {"length": 11, "limit": 10}
        assert not verdict.allowed

    def test_blocked_verdict_does_not_carry_the_content(self) -> None:
        policy = GuardrailPolicy(max_input_chars=4)
        secret = "correct horse battery staple"

        verdict = check_ingress(secret, policy)

        assert verdict.content == ""
        assert secret not in verdict.reason
        assert verdict.content_hash == content_hash(secret)


class TestPreRuntime:
    def test_catches_a_prompt_that_retrieval_pushed_over_the_limit(self) -> None:
        # The user's input alone fits; the assembled prompt does not. This is
        # the whole reason the check runs twice.
        policy = GuardrailPolicy(max_input_chars=20)
        assert check_ingress("a" * 15, policy).allowed

        verdict = check_pre_runtime("a" * 15 + "memories" + "b" * 10, policy)

        assert verdict.decision is GuardrailDecision.BLOCK
        assert verdict.stage is GuardrailStage.PRE_RUNTIME


class TestToolRequest:
    def test_allows_a_tool_on_the_allowlist(self) -> None:
        verdict = check_tool_request("search", ToolPolicy(allowed=["search"]))

        assert verdict.decision is GuardrailDecision.ALLOW

    def test_blocks_a_tool_the_agent_was_never_offered(self) -> None:
        verdict = check_tool_request("summarise", ToolPolicy(allowed=["search"]))

        assert verdict.decision is GuardrailDecision.BLOCK
        assert verdict.rule == "tool_not_allowed"
        assert verdict.subject == "summarise"

    def test_blocks_a_platform_blocked_tool_even_if_configuration_drifted(self) -> None:
        # `ToolPolicy` rejects these at configuration time, so reaching this
        # branch means something bypassed configuration. It must still fail.
        policy = ToolPolicy.model_construct(allowed=["shell"], max_calls_per_turn=4)

        verdict = check_tool_request("shell", policy)

        assert verdict.decision is GuardrailDecision.BLOCK
        assert verdict.rule == "blocked_tool"

    def test_budget_allows_calls_below_the_limit(self) -> None:
        assert check_tool_budget(1, ToolPolicy(max_calls_per_turn=2)).allowed

    def test_budget_blocks_once_exhausted(self) -> None:
        verdict = check_tool_budget(2, ToolPolicy(max_calls_per_turn=2))

        assert verdict.decision is GuardrailDecision.BLOCK
        assert verdict.rule == "tool_budget_exhausted"

    def test_zero_budget_blocks_the_first_call(self) -> None:
        assert not check_tool_budget(0, ToolPolicy(max_calls_per_turn=0)).allowed

    def test_filter_tools_drops_platform_blocked_names(self) -> None:
        policy = ToolPolicy.model_construct(allowed=["search", "bash"], max_calls_per_turn=4)

        assert filter_tools(policy) == ["search"]


class TestMessageRequest:
    def test_empty_allowlist_permits_any_active_agent(self) -> None:
        verdict = check_message_request("editor", GuardrailPolicy())

        assert verdict.decision is GuardrailDecision.ALLOW

    def test_named_allowlist_excludes_everyone_else(self) -> None:
        policy = GuardrailPolicy(allowed_message_recipients=["editor"])

        assert check_message_request("editor", policy).allowed
        blocked = check_message_request("auditor", policy)
        assert blocked.decision is GuardrailDecision.BLOCK
        assert blocked.rule == "recipient_not_allowed"

    def test_blocks_an_unknown_recipient(self) -> None:
        verdict = check_message_request("ghost", GuardrailPolicy(), recipient_exists=False)

        assert verdict.rule == "unknown_recipient"

    def test_blocks_an_agent_messaging_itself(self) -> None:
        verdict = check_message_request("writer", GuardrailPolicy(), sender_slug="writer")

        assert verdict.rule == "self_message"


class TestEgress:
    def test_allows_clean_output_unchanged(self) -> None:
        verdict = check_egress("A perfectly ordinary answer.", GuardrailPolicy())

        assert verdict.decision is GuardrailDecision.ALLOW
        assert verdict.content == "A perfectly ordinary answer."

    @pytest.mark.parametrize(
        "text",
        [
            f"here is the key {FAKE_AWS_KEY} ok",
            f"token: {FAKE_GITHUB_TOKEN}",
            f"use {FAKE_OPENAI_KEY} for now",
            f"bot {FAKE_SLACK_TOKEN} enabled",
            "-----BEGIN RSA PRIVATE KEY-----",
            "Authorization: Bearer abcdefghijklmnop",
        ],
    )
    def test_redacts_secret_shapes(self, text: str) -> None:
        verdict = check_egress(text, GuardrailPolicy(redact_secrets=True))

        assert verdict.decision is GuardrailDecision.REDACT
        assert REDACTION_PLACEHOLDER in verdict.content
        assert verdict.match_count >= 1

    def test_redacted_output_no_longer_contains_the_secret(self) -> None:
        verdict = check_egress(f"key={FAKE_AWS_KEY}", GuardrailPolicy())

        assert FAKE_AWS_KEY not in verdict.content
        assert FAKE_AWS_KEY not in verdict.reason
        assert FAKE_AWS_KEY not in verdict.rule

    def test_assigned_secret_keeps_the_label_and_drops_the_value(self) -> None:
        redacted, hits, rules = redact_secrets("API_KEY=s3cret-value-12345")

        assert hits == 1
        assert "assigned_secret" in rules
        assert redacted == f"API_KEY={REDACTION_PLACEHOLDER}"

    def test_disabling_secret_redaction_is_honoured(self) -> None:
        policy = GuardrailPolicy(redact_secrets=False)

        verdict = check_egress(f"key={FAKE_AWS_KEY}", policy)

        assert verdict.decision is GuardrailDecision.ALLOW

    def test_prohibited_pattern_redacts_by_default(self) -> None:
        policy = GuardrailPolicy(
            prohibited_output_patterns=[r"internal-only"], on_prohibited_output="redact"
        )

        verdict = check_egress("this is internal-only material", policy)

        assert verdict.decision is GuardrailDecision.REDACT
        assert "internal-only" not in verdict.content

    def test_prohibited_pattern_blocks_when_configured(self) -> None:
        policy = GuardrailPolicy(
            prohibited_output_patterns=[r"internal-only"], on_prohibited_output="block"
        )

        verdict = check_egress("this is internal-only material", policy)

        assert verdict.decision is GuardrailDecision.BLOCK
        assert verdict.content == ""

    def test_counts_every_match_not_just_the_first(self) -> None:
        policy = GuardrailPolicy(prohibited_output_patterns=[r"badword"])

        verdict = check_egress("badword badword badword", policy)

        assert verdict.match_count == 3

    def test_secret_redaction_runs_before_prohibited_patterns(self) -> None:
        # Both fire; the result must be free of each independently.
        policy = GuardrailPolicy(prohibited_output_patterns=[r"internal-only"])

        verdict = check_egress(f"internal-only {FAKE_AWS_KEY}", policy)

        assert FAKE_AWS_KEY not in verdict.content
        assert "internal-only" not in verdict.content
        assert verdict.match_count == 2

    def test_verdict_is_idempotent_on_already_clean_text(self) -> None:
        policy = GuardrailPolicy()
        once = check_egress(f"key={FAKE_AWS_KEY}", policy)

        twice = check_egress(once.content, policy)

        assert twice.decision is GuardrailDecision.ALLOW
        assert twice.content == once.content
